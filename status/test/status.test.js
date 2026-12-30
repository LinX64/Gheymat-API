import { afterEach, beforeEach, test } from "node:test";
import assert from "node:assert/strict";
import list from "../endpoints.json" with { type: "json" };
import worker, { emptyState, record, runChecks, StatusLog, view } from "../index.js";
import { accountMailRoutes, missingRoutes, paidAccountRoutes, paidApiRoutes, readSources, specRoutes, twoStepRoutes, wranglerRoutes } from "./routes.js";

const MINUTE = 60_000;
const STEP = 5 * MINUTE;
const OPEN = Date.UTC(2026, 11, 26, 8, 0);
const CLOSED = Date.UTC(2026, 11, 25, 8, 0);
const KEY = "test-key";
const LANGUAGES = ["en", "fa", "de", "tr"];
const endpoints = list.services.flatMap((service) => service.endpoints);
const byUrl = new Map(endpoints.map((endpoint) => [endpoint.url, endpoint]));
const ids = endpoints.map(({ id }) => id);
const every = (result, changes = {}) => ({ ...Object.fromEntries(ids.map((id) => [id, result])), ...changes });
const iso = (ms) => new Date(ms).toISOString();

const jsonReply = (status, body) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
const htmlReply = (status) => new Response("<html></html>", { status, headers: { "content-type": "text/html; charset=utf-8" } });

function healthy(url, now, withKey) {
  const { id, status, type, keyed } = byUrl.get(url);
  if (type === "html") return htmlReply(status);
  if (id === "price-feed") return jsonReply(200, { generatedAt: iso(now - MINUTE) });
  if (id === "live-rates") return jsonReply(200, { updatedAt: iso(now - MINUTE) });
  return jsonReply(keyed && withKey ? 200 : status, { any: 1 });
}

function network(now, changes = {}) {
  const calls = [];
  const fetchFn = async (url, init) => {
    const { id } = byUrl.get(url);
    calls.push({ id, init });
    const change = changes[id];
    const reply = Array.isArray(change) ? change.shift() : change;
    return reply ? reply() : healthy(url, now, Boolean(init.headers.authorization));
  };
  return { fetchFn, calls, count: (id) => calls.filter((call) => call.id === id).length };
}

async function outcome(id, reply, { key, now = OPEN } = {}) {
  const net = network(now, { [id]: reply });
  const results = await runChecks(key, now, net.fetchFn);
  return { result: results[id], results, calls: net.count(id) };
}

function run(steps, start = OPEN, state = emptyState()) {
  return steps.reduce((current, results, index) => record(current, results, start + index * STEP), state);
}

const service = (state, id, now = Date.parse(state.checkedAt)) => view(state, now).services.find((one) => one.id === id);

test("a healthy round is all ok and only sends plain GET requests", async () => {
  const net = network(OPEN);
  assert.deepEqual(await runChecks(undefined, OPEN, net.fetchFn), every("ok"));
  assert.equal(net.calls.length, endpoints.length);
  for (const { init } of net.calls) {
    assert.equal(init.method, "GET");
    assert.equal(init.redirect, "manual");
    assert.equal(init.body, undefined);
    assert.equal(init.headers.authorization, undefined);
    assert.ok(init.signal);
  }
});

test("the worst round stays inside the free plan's 50 subrequests and 6 open connections", async () => {
  let open = 0;
  let most = 0;
  let calls = 0;
  await runChecks(undefined, OPEN, async () => {
    calls += 1;
    open += 1;
    most = Math.max(most, open);
    await new Promise((done) => setImmediate(done));
    open -= 1;
    throw new TypeError("network");
  });
  assert.ok(calls + 1 <= 50, `${calls}`);
  assert.ok(most <= 6, `${most}`);
});

test("a wrong status, an HTML page, a redirect, an empty body and a broken body are all bad", async () => {
  assert.equal((await outcome("ask", () => jsonReply(404, { error: "not_found" }))).result, "bad");
  assert.equal((await outcome("ask", () => jsonReply(200, { ok: true }))).result, "bad");
  assert.equal((await outcome("ask", () => htmlReply(405))).result, "bad");
  assert.equal((await outcome("home", () => jsonReply(200, {}))).result, "bad");
  assert.equal((await outcome("home", () => new Response(null, { status: 301, headers: { location: "/x" } }))).result, "bad");
  assert.equal((await outcome("spec", () => jsonReply(200, {}))).result, "bad");
  assert.equal((await outcome("spec", () => new Response("{", { headers: { "content-type": "application/json" } }))).result, "bad");
});

test("a timeout is bad after one retry and does not stop the other checks", async () => {
  const timeout = () => { throw new DOMException("timed out", "TimeoutError"); };
  const { result, results, calls } = await outcome("rates", timeout);
  assert.equal(result, "bad");
  assert.equal(calls, 2);
  assert.deepEqual(results, every("ok", { rates: "bad" }));
});

test("a good retry counts as ok", async () => {
  const { result, calls } = await outcome("contact", [() => jsonReply(502, {})]);
  assert.deepEqual([result, calls], ["ok", 2]);
});

test("with a key the data endpoints must answer 200 with content, and only they get the key", async () => {
  const net = network(OPEN);
  assert.deepEqual(await runChecks(KEY, OPEN, net.fetchFn), every("ok"));
  const keyed = net.calls.filter(({ init }) => init.headers.authorization === `Bearer ${KEY}`).map(({ id }) => id);
  assert.deepEqual(keyed, ["rates", "rate", "history", "forecast"]);
  assert.equal((await outcome("rate", () => jsonReply(200, {}), { key: KEY })).result, "bad");
  assert.equal((await outcome("rate", () => jsonReply(503, { error: "data_unavailable" }), { key: KEY })).result, "bad");
});

test("a refused key is unknown and is not retried", async () => {
  for (const status of [401, 403, 429]) {
    const { result, calls } = await outcome("rate", () => jsonReply(status, { error: "refused" }), { key: KEY });
    assert.deepEqual([result, calls], ["unknown", 1]);
  }
  assert.equal((await outcome("rate", () => jsonReply(429, { error: "too_many_requests" }))).result, "unknown");
  assert.equal((await outcome("rate", () => jsonReply(403, { error: "forbidden" }))).result, "bad");
});

test("prices must be fresh in the publishing window and are paused outside it", async () => {
  const stale = () => jsonReply(200, { generatedAt: iso(OPEN - 11 * MINUTE) });
  assert.equal((await outcome("price-feed", stale)).result, "bad");
  assert.equal((await outcome("price-feed", () => jsonReply(200, { schema: 1 }))).result, "bad");
  assert.equal((await outcome("price-feed", () => htmlReply(200))).result, "bad");
  const closed = await outcome("price-feed", stale, { now: CLOSED });
  assert.deepEqual([closed.result, closed.calls], ["paused", 0]);
});

test("old live website prices are bad in the publishing window and only there", async () => {
  const aged = (now, minutes) => () => jsonReply(200, { updatedAt: iso(now - minutes * MINUTE), rates: { usd: 1 } });
  const at = async (now, minutes) => (await outcome("live-rates", aged(now, minutes), { now })).result;
  assert.equal(await at(OPEN, 18), "ok");
  assert.equal(await at(OPEN, 19), "bad");
  assert.equal((await outcome("live-rates", () => jsonReply(200, { rates: { usd: 1 } }))).result, "bad");
  assert.equal(await at(CLOSED, 600), "ok");
  const opening = Date.UTC(2026, 11, 26, 4, 30);
  assert.equal(await at(opening + 15 * MINUTE, 600), "ok");
  assert.equal(await at(opening + 20 * MINUTE, 600), "bad");
  assert.equal((await outcome("live-rates", () => jsonReply(503, {}), { now: CLOSED })).result, "bad");
});

test("empty state is unknown and has the served shape", () => {
  const out = view(emptyState(), OPEN);
  assert.deepEqual([out.checkedAt, out.since, out.state, out.incidents], [null, null, "unknown", []]);
  assert.deepEqual(out.services.map(({ id }) => id), ["prices", "data-api", "ask-help", "accounts", "checkout", "website"]);
  for (const one of out.services) assert.deepEqual([one.state, one.uptime, one.days], ["unknown", null, []]);
});

test("the served document holds only the agreed fields", () => {
  const out = view(run([every("bad"), every("bad")]), OPEN + STEP);
  assert.deepEqual(Object.keys(out), ["checkedAt", "since", "state", "services", "incidents"]);
  assert.deepEqual([out.checkedAt, out.since, out.state], [iso(OPEN + STEP), "2026-12-26", "outage"]);
  for (const one of out.services) {
    assert.deepEqual(Object.keys(one), ["id", "name", "state", "uptime", "days", "endpoints"]);
    assert.deepEqual(Object.keys(one.days[0]), ["d", "ok", "bad"]);
    for (const endpoint of one.endpoints) assert.deepEqual(Object.keys(endpoint), ["id", "name", "method", "path", "state"]);
  }
  for (const incident of out.incidents) assert.deepEqual(Object.keys(incident), ["service", "endpoint", "startedAt", "endedAt"]);
});

test("two failures in a row open an incident dated at the first, the first good check closes it", () => {
  const down = every("ok", { ask: "bad" });
  const once = run([every("ok"), down]);
  assert.deepEqual([service(once, "ask-help").state, once.incidents], ["operational", []]);
  const twice = record(once, down, OPEN + 2 * STEP);
  const incident = { service: "ask-help", endpoint: "ask", startedAt: iso(OPEN + STEP), endedAt: null };
  assert.deepEqual(twice.incidents, [incident]);
  assert.equal(service(twice, "ask-help").state, "degraded");
  assert.equal(view(twice, OPEN + 2 * STEP).state, "degraded");
  const still = record(twice, down, OPEN + 3 * STEP);
  assert.deepEqual(still.incidents, [incident]);
  const back = record(still, every("ok"), OPEN + 4 * STEP);
  assert.deepEqual(back.incidents, [{ ...incident, endedAt: iso(OPEN + 4 * STEP) }]);
  assert.equal(service(back, "ask-help").state, "operational");
  assert.deepEqual(service(back, "ask-help").days, [{ d: "2026-12-26", ok: 7, bad: 3 }]);
  assert.equal(service(back, "ask-help").uptime, 70);
});

test("flapping never opens an incident but its failed checks are counted", () => {
  const down = every("ok", { home: "bad" });
  const state = run([every("ok"), down, every("ok"), down, every("ok")]);
  assert.deepEqual(state.incidents, []);
  assert.deepEqual(service(state, "website").days, [{ d: "2026-12-26", ok: 13, bad: 2 }]);
});

test("a first check that fails is not called operational", () => {
  assert.equal(service(run([every("bad")]), "checkout").state, "unknown");
});

test("a failed check after a gap is not called operational", () => {
  assert.equal(service(record(run([every("ok")]), every("bad"), OPEN + 60 * MINUTE), "checkout").state, "unknown");
});

test("failures split by a pause, an unknown result or missed checks are not in a row", () => {
  const down = every("ok", { "price-feed": "bad" });
  for (const between of ["paused", "unknown"]) {
    assert.deepEqual(run([down, every("ok", { "price-feed": between }), down]).incidents, []);
  }
  assert.deepEqual(record(run([down]), down, OPEN + 60 * MINUTE).incidents, []);
});

test("an open price incident ends when the market closes", () => {
  const down = every("ok", { "price-feed": "bad" });
  const paused = run([down, down, every("ok", { "price-feed": "paused" })]);
  assert.equal(paused.incidents[0].endedAt, iso(OPEN + 2 * STEP));
  assert.equal(service(paused, "prices").state, "paused");
  assert.equal(record(paused, every("ok"), OPEN + 3 * STEP).incidents[0].endedAt, iso(OPEN + 2 * STEP));
});

test("a service with an unchecked endpoint is unknown, one that is down is still shown", () => {
  const refused = every("ok", { rates: "unknown" });
  assert.equal(service(run([refused]), "data-api").state, "unknown");
  const failing = every("ok", { rates: "unknown", forecast: "bad" });
  assert.equal(service(run([failing, failing]), "data-api").state, "degraded");
});

test("paused and unknown are not counted and do not lower the overall state", () => {
  const quiet = every("ok", { "price-feed": "paused", rates: "unknown", rate: "unknown", history: "unknown", forecast: "unknown", spec: "unknown", mcp: "unknown" });
  const state = run([quiet]);
  assert.deepEqual([service(state, "prices").state, service(state, "data-api").state], ["paused", "unknown"]);
  for (const id of ["prices", "data-api"]) assert.deepEqual([service(state, id).days, service(state, id).uptime], [[], null]);
  assert.equal(view(state, OPEN).state, "operational");
});

test("a service is out only when all its checked endpoints are down", () => {
  const down = every("ok", { ask: "bad", help: "bad" });
  const out = view(run([down, down]), OPEN + STEP);
  assert.equal(out.services.find(({ id }) => id === "ask-help").state, "outage");
  assert.equal(out.state, "degraded");
});

test("uptime is never rounded up to 100", () => {
  const state = { ...run([every("ok")]), days: { checkout: [{ d: "2026-12-26", ok: 99_999, bad: 1 }] } };
  assert.equal(service(state, "checkout").uptime, 99.99);
});

test("old results are shown as unknown when the checker stops, and the gap is not filled in", () => {
  const state = run([every("ok")]);
  assert.equal(view(state, OPEN + 15 * MINUTE).state, "operational");
  const late = view(state, OPEN + 16 * MINUTE);
  assert.equal(late.state, "unknown");
  assert.equal(late.checkedAt, iso(OPEN));
  const later = record(state, every("ok"), OPEN + 3 * 86_400_000);
  assert.deepEqual(service(later, "checkout").days.map(({ d }) => d), ["2026-12-26", "2026-12-29"]);
});

test("a new UTC day starts its own count", () => {
  const state = run([every("ok"), every("ok"), every("ok")], Date.UTC(2026, 11, 26, 23, 52));
  assert.deepEqual(service(state, "checkout").days, [{ d: "2026-12-26", ok: 2, bad: 0 }, { d: "2026-12-27", ok: 1, bad: 0 }]);
});

test("90 days and their incidents are kept, an open incident is never dropped", () => {
  const day = 86_400_000;
  const down = every("ok", { ask: "bad" });
  let state = run([every("ok", { ask: "bad", home: "bad" }), every("ok", { ask: "bad", home: "bad" })], OPEN - STEP);
  for (let n = 1; n <= 95; n += 1) state = record(state, down, OPEN + n * day);
  const { days } = service(state, "checkout");
  assert.equal(days.length, 90);
  assert.deepEqual([days[0].d, days.at(-1).d], [iso(OPEN + 6 * day).slice(0, 10), iso(OPEN + 95 * day).slice(0, 10)]);
  assert.equal(state.since, "2026-12-26");
  assert.deepEqual(state.incidents.map(({ endpoint, endedAt }) => [endpoint, endedAt]), [["ask", null]]);
});

test("at most 50 incidents are kept, newest first, the open one included", () => {
  const down = every("ok", { ask: "bad" });
  const flap = every("ok", { ask: "bad", home: "bad" });
  let state = run([down, down]);
  for (let n = 1; n <= 60; n += 1) state = run([flap, flap, down], OPEN + n * 3 * STEP, state);
  assert.equal(state.incidents.length, 50);
  assert.equal(state.incidents.at(-1).endpoint, "ask");
  const starts = state.incidents.map(({ startedAt }) => startedAt);
  assert.deepEqual(starts, starts.toSorted().reverse());
});

test("an overlapping or repeated run is ignored", () => {
  const state = run([every("ok"), every("ok")]);
  assert.equal(record(state, every("bad"), OPEN), state);
  assert.equal(record(state, every("bad"), OPEN + STEP), state);
});

const saved = { fetch: globalThis.fetch, caches: globalThis.caches, now: Date.now };
let cache;

function makeEnv() {
  const values = new Map();
  const storage = { get: async (key) => values.get(key), put: async (key, value) => void values.set(key, structuredClone(value)) };
  const object = new StatusLog({ storage });
  return { STATUS: { idFromName: (name) => name, get: () => ({ fetch: (url, init) => object.fetch(new Request(url, init)) }) } };
}

const ctx = { waitUntil: (promise) => promise };
const ask = (env, method = "GET") => worker.fetch(new Request("https://gheymatapp.com/live/status.json", { method }), env, ctx);

beforeEach(() => {
  cache = new Map();
  globalThis.caches = { default: { match: async (key) => cache.get(key)?.clone(), put: async (key, value) => void cache.set(key, value) } };
});

afterEach(() => {
  globalThis.fetch = saved.fetch;
  globalThis.caches = saved.caches;
  Date.now = saved.now;
});

test("a scheduled run is saved and served without the key", async () => {
  const env = { ...makeEnv(), STATUS_API_KEY: KEY };
  Date.now = () => OPEN + MINUTE;
  globalThis.fetch = network(OPEN).fetchFn;
  await worker.scheduled({ scheduledTime: OPEN }, env);
  const response = await ask(env);
  assert.equal(response.status, 200);
  assert.equal(response.headers.get("content-type"), "application/json");
  assert.equal(response.headers.get("cache-control"), "public, max-age=60");
  const text = await response.text();
  assert.ok(!text.includes(KEY) && !text.includes("internal") && !text.includes("reason"));
  assert.deepEqual([JSON.parse(text).state, JSON.parse(text).checkedAt], ["operational", iso(OPEN)]);
  const head = await ask(env, "HEAD");
  assert.deepEqual([head.status, await head.text()], [200, ""]);
});

test("a cached answer keeps the one minute limit when the edge cache rewrites it", async () => {
  const env = makeEnv();
  await ask(env);
  const [[key, stored]] = cache;
  cache.set(key, new Response(await stored.text(), { headers: { "content-type": "application/json", "cache-control": "public, max-age=14400" } }));
  const response = await ask(env);
  assert.deepEqual([response.status, response.headers.get("cache-control"), response.headers.get("content-type")], [200, "public, max-age=60", "application/json"]);
  assert.equal((await response.json()).state, "unknown");
});

test("the public route is read only", async () => {
  for (const method of ["POST", "PUT", "DELETE", "OPTIONS"]) {
    const response = await ask(makeEnv(), method);
    assert.deepEqual([response.status, response.headers.get("allow")], [405, "GET, HEAD"]);
  }
});

test("an unreadable store answers 503 and is not cached, and a failed save fails the run", async () => {
  const env = { STATUS: { idFromName: (name) => name, get: () => ({ fetch: async () => new Response(null, { status: 500 }) }) } };
  const response = await ask(env);
  assert.deepEqual([response.status, response.headers.get("cache-control"), cache.size], [503, "no-store", 0]);
  globalThis.fetch = network(OPEN).fetchFn;
  await assert.rejects(worker.scheduled({ scheduledTime: OPEN }, env), /status_not_saved_500/);
});

test("the list is complete: unique ids, four languages, https and a reason for each internal route", () => {
  assert.equal(new Set(ids).size, ids.length);
  for (const one of [...list.services, ...endpoints]) {
    assert.deepEqual(Object.keys(one.name), LANGUAGES);
    assert.ok(Object.values(one.name).every(Boolean), one.id);
  }
  for (const { url, path, status, type } of endpoints) {
    assert.equal(new URL(url).protocol, "https:");
    assert.ok(path.startsWith("/") && Number.isInteger(status) && ["json", "html"].includes(type), url);
  }
  for (const { route, reason } of list.internal) assert.ok(reason && !route.includes("*"), route);
});

test("every route of this repository is in status/endpoints.json, shown or internal with a reason", () => {
  assert.deepEqual(missingRoutes(readSources(), list), [], "add these to status/endpoints.json and update the docs");
});

test("the guard reads the routes that exist today", () => {
  const { spec, paidApi, paidAccount, twoStep, accountMail, wranglers } = readSources();
  assert.ok(specRoutes(spec).includes("data.gheymatapp.com/v1/forecast/{code}"));
  assert.deepEqual([...new Set(paidApiRoutes(paidApi))].toSorted(), [
    "data.gheymatapp.com/v1/account/*", "data.gheymatapp.com/v1/checkout", "data.gheymatapp.com/v1/checkout/*", "data.gheymatapp.com/v1/checkout/claim",
    "data.gheymatapp.com/v1/forecast/*", "data.gheymatapp.com/v1/history/*", "data.gheymatapp.com/v1/mcp", "data.gheymatapp.com/v1/openapi.json",
    "data.gheymatapp.com/v1/rates/*", "data.gheymatapp.com/v1/stripe/webhook",
  ]);
  assert.ok(paidAccountRoutes(paidAccount).includes("data.gheymatapp.com/v1/account/billing"));
  assert.deepEqual([...new Set(twoStepRoutes(twoStep))].toSorted(), ["check", "confirm", "key", "off", "recover", "start"].map((action) => `data.gheymatapp.com/v1/account/2fa/${action}`));
  assert.deepEqual(accountMailRoutes(accountMail), ["api.gheymatapp.com/v1/account/reset", "api.gheymatapp.com/v1/account/verify", "api.gheymatapp.com/v1/account/message"]);
  assert.deepEqual([...new Set(wranglers.flatMap(wranglerRoutes))].toSorted(), [
    "admin.gheymatapp.com", "api.gheymatapp.com/v1/account/*", "data.gheymatapp.com", "gheymatapp.com/live/status.json",
  ]);
});

test("the guard fails for a made-up route in each source", () => {
  const real = readSources();
  const spec = JSON.parse(real.spec);
  spec.paths["/v1/made-up/{code}"] = { get: {} };
  const cases = [
    [{ spec: JSON.stringify(spec) }, "data.gheymatapp.com/v1/made-up/{code}"],
    [{ paidApi: `${real.paidApi}\nif (path === "made-up") return handleMadeUp(request);` }, "data.gheymatapp.com/v1/made-up"],
    [{ paidApi: `${real.paidApi}\nif (rest[0] === "made-up") return handleMadeUp(request);` }, "data.gheymatapp.com/v1/made-up/*"],
    [{ paidApi: `${real.paidApi}\nif (path.startsWith("made/")) return handleMade(request);` }, "data.gheymatapp.com/v1/made/*"],
    [{ twoStep: `${real.twoStep}\nif (action === "made-up") return madeUp(request);` }, "data.gheymatapp.com/v1/account/2fa/made-up"],
    [{ paidAccount: `${real.paidAccount}\ncase "POST account/made-up":` }, "data.gheymatapp.com/v1/account/made-up"],
    [{ accountMail: real.accountMail.replace("const ROUTES = {", 'const ROUTES = { "/v1/account/made-up": reset,') }, "api.gheymatapp.com/v1/account/made-up"],
    [{ wranglers: [...real.wranglers, 'routes = [\n  { pattern = "gheymatapp.com/made-up", zone_name = "gheymatapp.com" }\n]'] }, "gheymatapp.com/made-up"],
    [{ wranglers: [...real.wranglers, 'route = "made-up.gheymatapp.com/*"'] }, "made-up.gheymatapp.com/*"],
    [{ wranglers: [...real.wranglers, "routes = [\n  { pattern = 'gheymatapp.com/made-up', zone_name = 'gheymatapp.com' }\n]"] }, "gheymatapp.com/made-up"],
    [{ wranglers: [...real.wranglers, 'route = "api.gheymatapp.com/v1/*"'] }, "api.gheymatapp.com/v1/*"],
    [{ wranglers: [...real.wranglers, 'routes = ["api.gheymatapp.com/v1/made-up"]'] }, "api.gheymatapp.com/v1/made-up"],
  ];
  for (const [change, route] of cases) assert.deepEqual(missingRoutes({ ...real, ...change }, list), [route]);
});
