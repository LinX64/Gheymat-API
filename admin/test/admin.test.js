import assert from "node:assert/strict";
import { afterEach, beforeEach, test } from "node:test";
import { resetKeys } from "../access.js";
import worker, { Ledger } from "../index.js";
import { actions, customer, customers, history, list, overview } from "../public/view.js";
import { encode, matchingStep } from "../totp.js";

const TEAM = "team.cloudflareaccess.com";
const HOST = "https://admin.gheymatapp.com";
const SECRET = encode(new TextEncoder().encode("12345678901234567890"));
const RSA = { name: "RSASSA-PKCS1-v1_5", modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: "SHA-256" };
const pair = await crypto.subtle.generateKey(RSA, true, ["sign", "verify"]);
const other = await crypto.subtle.generateKey(RSA, true, ["sign", "verify"]);
const jwk = { ...(await crypto.subtle.exportKey("jwk", pair.publicKey)), kid: "k1" };
const real = { fetch: globalThis.fetch, now: Date.now, error: console.error };
let clock;

const b64 = (value) => Buffer.from(value).toString("base64url");

async function token(claims = {}, { key = pair.privateKey, header = {} } = {}) {
  const seconds = Math.floor(clock / 1000);
  const all = { iss: `https://${TEAM}`, aud: ["aud-1"], email: "Owner@example.com", sub: "owner-1", iat: seconds, nbf: seconds, exp: seconds + 3600, ...claims };
  const signed = `${b64(JSON.stringify({ alg: "RS256", kid: "k1", ...header }))}.${b64(JSON.stringify(all))}`;
  return `${signed}.${b64(new Uint8Array(await crypto.subtle.sign("RSASSA-PKCS1-v1_5", key, new TextEncoder().encode(signed))))}`;
}

function storage() {
  const values = new Map();
  let alarm = null;
  return {
    getAlarm: async () => alarm,
    setAlarm: async (at) => {
      alarm = at;
    },
    get: async (key) => values.get(key),
    put: async (key, value) => void (typeof key === "string" ? values.set(key, value) : Object.entries(key).map(([k, v]) => values.set(k, v))),
    delete: async (keys) => void [keys].flat().map((key) => values.delete(key)),
    list: async ({ prefix, reverse = false, limit = Number.POSITIVE_INFINITY, end }) => {
      const found = [...values].filter(([key]) => key.startsWith(prefix) && (!end || key < end)).sort(([a], [b]) => (a < b ? -1 : 1));
      return new Map((reverse ? found.reverse() : found).slice(0, limit));
    },
  };
}

function world(extra = {}) {
  const ledger = new Ledger({ storage: storage() });
  const calls = [];
  const answer = (name) => async (...args) => {
    calls.push([name, ...args]);
    return { ok: true };
  };
  const people = [{ id: "u1", uid: "u1", email: null, plan: "trial", status: "active", created: 5, ips: [], usage: null }];
  const env = {
    TEAM_DOMAIN: TEAM,
    ACCESS_AUD: "aud-1",
    ADMIN_EMAIL: "owner@example.com",
    TOTP_SECRET: SECRET,
    LEDGER: { idFromName: (name) => name, get: () => ({ fetch: (url, init) => ledger.fetch(new Request(url, init)) }) },
    ASSETS: { fetch: async () => new Response("page", { headers: { "content-type": "text/html" } }) },
    API: {
      list: async () => ({ customers: people, truncated: false }),
      change: answer("change"),
      giveByEmail: answer("give"),
      cancelByEmail: answer("cancel"),
    },
    USERS: { byId: async (ids) => Object.fromEntries(ids.map((id) => [id, { email: `${id}@example.com`, joined: 7 }])), confirmed: async (email) => (email === "known@example.com" ? "u7" : null) },
    ...extra,
  };
  const send = async (path, { body, cookie, jwt, headers = {}, method } = {}) =>
    worker.fetch(
      new Request(HOST + path, {
        method: method ?? (body === undefined ? "GET" : "POST"),
        headers: {
          ...(jwt === null ? {} : { "cf-access-jwt-assertion": jwt ?? (await token()) }),
          ...(body === undefined ? {} : { origin: HOST, "content-type": "application/json" }),
          ...(cookie ? { cookie } : {}),
          ...headers,
        },
        ...(body === undefined ? {} : { body: typeof body === "string" ? body : JSON.stringify(body) }),
      }),
      env,
    );
  const unlock = async (options) => send("/api/unlock", { body: { code: await code() }, ...options });
  const cookie = async () => (await unlock()).headers.get("set-cookie").split(";")[0];
  const entries = async () => (await (await send("/api/history")).json()).entries;
  return { env, calls, send, unlock, cookie, entries };
}

async function code(at = clock) {
  for (let n = 0; n < 1_000_000; n++) {
    const guess = String(n).padStart(6, "0");
    if (known.has(`${Math.floor(at / 30_000)}:${guess}`)) return guess;
  }
  throw new Error("no code");
}

const known = new Set();
async function learn(at) {
  const { createHmac } = await import("node:crypto");
  const step = Math.floor(at / 30_000);
  const counter = Buffer.alloc(8);
  counter.writeBigUInt64BE(BigInt(step));
  const mac = createHmac("sha1", "12345678901234567890").update(counter).digest();
  const value = mac.readUInt32BE(mac[19] & 15) & 0x7fffffff;
  const text = String(value % 1_000_000).padStart(6, "0");
  known.add(`${step}:${text}`);
  return text;
}

beforeEach(async () => {
  clock = 1_800_000_000_000;
  Date.now = () => clock;
  console.error = () => {};
  known.clear();
  await learn(clock);
  resetKeys();
  globalThis.fetch = async (url) => {
    assert.equal(url, `https://${TEAM}/cdn-cgi/access/certs`);
    return Response.json({ keys: [jwk] });
  };
});

afterEach(() => {
  globalThis.fetch = real.fetch;
  Date.now = real.now;
  console.error = real.error;
});

test("the code follows the published test values", async () => {
  assert.notEqual(await matchingStep(SECRET, "287082", 59_000), null);
  assert.notEqual(await matchingStep(SECRET, "081804", 1_111_111_109_000), null);
  assert.equal(await matchingStep(SECRET, "287082", 200_000), null);
  await assert.rejects(matchingStep("ABCD", "123456", 0));
  await assert.rejects(matchingStep("01!!", "123456", 0));
});

test("nobody but the owner gets in, not even to the page files", async () => {
  const { send } = world();
  const good = await token();
  const [head, , sign] = good.split(".");
  const none = `${b64(JSON.stringify({ alg: "none", kid: "k1" }))}.${good.split(".")[1]}.`;
  const swapped = `${head}.${b64(JSON.stringify({ iss: `https://${TEAM}`, aud: ["aud-1"], email: "owner@example.com", sub: "x", exp: clock }))}.${sign}`;
  const seconds = clock / 1000;
  const bad = [
    null,
    "x",
    "a.b.c",
    none,
    swapped,
    `${good}.x`,
    "x".repeat(9000),
    await token({ email: "someone@example.com" }),
    await token({ email: undefined }),
    await token({ aud: ["other"] }),
    await token({ iss: "https://evil.cloudflareaccess.com" }),
    await token({ exp: seconds - 1 }),
    await token({ exp: undefined }),
    await token({ nbf: seconds + 600 }),
    await token({ sub: "" }),
    await token({}, { key: other.privateKey }),
    await token({}, { header: { kid: "k9" } }),
  ];
  for (const jwt of bad) for (const path of ["/", "/app.js", "/api/customers", "/api/history"]) assert.equal((await send(path, { jwt })).status, 403);
  assert.equal((await send("/", {})).status, 200);
});

test("a missing setting closes everything", async () => {
  for (const key of ["TEAM_DOMAIN", "ACCESS_AUD", "ADMIN_EMAIL", "TOTP_SECRET"]) assert.equal((await world({ [key]: "" }).send("/")).status, 503);
});

test("every answer carries the safety headers", async () => {
  const { send } = world();
  for (const answer of [await send("/"), await send("/", { jwt: null }), await send("/api/customers"), await send("/api/none")]) {
    assert.match(answer.headers.get("content-security-policy"), /default-src 'none'.*frame-ancestors 'none'/);
    assert.equal(answer.headers.get("cache-control"), "no-store");
  }
});

test("changes need the code, the right origin, JSON and a small body", async () => {
  const { send, cookie, calls } = world();
  const body = { id: "u1", action: { type: "block" } };
  assert.equal((await send("/api/change", { body })).status, 403);
  assert.equal((await send("/api/give", { body: { email: "a@example.com" } })).status, 403);
  assert.equal((await send("/api/change", { body, cookie: "__Host-unlock=guess" })).status, 403);
  const open = await cookie();
  assert.equal((await send("/api/change", { body, cookie: open, headers: { origin: "https://evil.example" } })).status, 403);
  assert.equal((await send("/api/change", { body, cookie: open, headers: { "content-type": "text/plain" } })).status, 415);
  assert.equal((await send("/api/change", { body: "x".repeat(5000), cookie: open })).status, 400);
  assert.equal((await send("/api/change", { body: "[]", cookie: open })).status, 400);
  assert.equal((await send("/api/change", { cookie: open })).status, 404);
  assert.equal((await send("/api/change", { body, cookie: open, jwt: await token({ sub: "owner-2" }) })).status, 403);
  assert.deepEqual(calls, []);
  assert.equal((await send("/api/change", { body, cookie: open })).status, 200);
  assert.deepEqual(calls, [["change", "u1", { type: "block" }]]);
  clock += 10 * 60_000 + 1;
  assert.equal((await send("/api/change", { body, cookie: open })).status, 403);
});

test("a code works once, and wrong codes lock", async () => {
  const { send, unlock } = world();
  const first = await unlock();
  assert.match(first.headers.get("set-cookie"), /^__Host-unlock=[a-f0-9]{64}; Path=\/; Max-Age=600; Secure; HttpOnly; SameSite=Strict$/);
  assert.equal((await unlock()).status, 403);
  for (const wrong of ["", "12345", 123456, null]) assert.equal((await send("/api/unlock", { body: { code: wrong } })).status, 403);
  clock += 60_000;
  await learn(clock);
  assert.equal((await unlock()).status, 429);
  clock += 15 * 60_000;
  await learn(clock);
  assert.equal((await unlock()).status, 200);
});

test("locks get longer until a right code, and show in the history", async () => {
  const { send, unlock, entries } = world();
  const wrong = async () => (await send("/api/unlock", { body: { code: "x" } })).status;
  const five = async () => assert.deepEqual([await wrong(), await wrong(), await wrong(), await wrong(), await wrong(), await wrong()], [403, 403, 403, 403, 403, 429]);
  await five();
  clock += 15 * 60_000;
  await five();
  clock += 15 * 60_000;
  assert.equal(await wrong(), 429);
  clock += 15 * 60_000;
  await learn(clock);
  assert.equal((await unlock()).status, 200);
  assert.deepEqual((await entries()).map((e) => e.action.type), ["locked", "locked"]);
});

test("slow guessing locks too", async () => {
  const { send } = world();
  const seen = [];
  for (let i = 0; i < 6; i++) {
    seen.push((await send("/api/unlock", { body: { code: "x" } })).status);
    if (i < 4) clock += 60 * 60_000;
  }
  assert.deepEqual(seen, [403, 403, 403, 403, 403, 429]);
});

test("a block still works when emails are down, a delete does not", async () => {
  const w = world();
  const cookie = await w.cookie();
  w.env.USERS.byId = w.env.USERS.confirmed = async () => {
    throw new Error("down");
  };
  assert.equal((await w.send("/api/change", { body: { id: "u1", email: "u1@example.com", action: { type: "block" } }, cookie })).status, 200);
  assert.equal((await w.send("/api/change", { body: { id: "u1", email: "u1@example.com", action: { type: "delete" }, confirm: "u1@example.com" }, cookie })).status, 502);
  assert.equal((await w.send("/api/give", { body: { email: "known@example.com", plan: "pro", until: null }, cookie })).status, 502);
  assert.deepEqual(w.calls.map(([name]) => name), ["change"]);
});

test("every change is in the history, also when it fails", async () => {
  const w = world();
  const cookie = await w.cookie();
  await w.send("/api/change", { body: { id: "u1", action: { type: "limit", limit: 9 }, why: "w".repeat(200) }, cookie });
  w.env.API.change = async () => ({ ok: false, status: 409, error: "subscription_active" });
  const refused = await w.send("/api/change", { body: { id: "u1", action: { type: "delete" }, confirm: "U1@example.com" }, cookie });
  assert.deepEqual([refused.status, (await refused.json()).error], [409, "subscription_active"]);
  w.env.API.change = async () => {
    throw new Error("down");
  };
  assert.equal((await w.send("/api/change", { body: { id: "u1", action: { type: "block" } }, cookie })).status, 502);
  const entries = await w.entries();
  assert.deepEqual(entries.map((e) => e.state).sort(), ["done", "failed", "failed"]);
  const limited = entries.find((e) => e.action.type === "limit");
  assert.deepEqual([limited.email, limited.why.length], ["u1@example.com", 80]);
});

test("history ends after a year without any new change", async () => {
  const store = storage();
  const ledger = new Ledger({ storage: store });
  await ledger.start({ entry: { id: "u1" }, now: clock });
  assert.equal(await store.getAlarm(), clock + 86_400_000);
  clock += 363 * 86_400_000;
  await ledger.alarm();
  assert.equal((await ledger.history()).entries.length, 1);
  assert.equal(await store.getAlarm(), clock + 86_400_000);
  clock += 2 * 86_400_000;
  await ledger.alarm();
  assert.equal((await ledger.history()).entries.length, 0);
});

test("nothing runs when the history cannot be written", async () => {
  const w = world();
  const cookie = await w.cookie();
  const { get } = w.env.LEDGER;
  w.env.LEDGER.get = () => ({ fetch: async (url, init) => (JSON.parse(init.body).op === "start" ? new Response("", { status: 500 }) : get().fetch(url, init)) });
  assert.equal((await w.send("/api/change", { body: { id: "u1", action: { type: "block" } }, cookie })).status, 502);
  assert.deepEqual(w.calls, []);
});

test("deleting needs the right email and clears it from the history", async () => {
  const w = world();
  const cookie = await w.cookie();
  await w.send("/api/change", { body: { id: "u1", action: { type: "ips", ips: ["203.0.113.9"] }, why: "private note" }, cookie });
  await w.send("/api/give", { body: { email: "U1@example.com", plan: "pro", until: null, why: "private note" }, cookie });
  assert.equal((await w.send("/api/change", { body: { id: "u1", email: "x@example.com", action: { type: "delete" }, confirm: "x@example.com" }, cookie })).status, 400);
  assert.equal((await w.send("/api/change", { body: { id: "u1", action: { type: "delete" }, confirm: "u1@example.com" }, cookie })).status, 200);
  assert.doesNotMatch(JSON.stringify(await w.entries()), /u1@example\.com|private note|203\.0/i);
});

test("free access goes to a confirmed account, otherwise it waits for the email", async () => {
  const w = world();
  const cookie = await w.cookie();
  for (const email of ["known@example.com", "new@example.com"]) assert.equal((await w.send("/api/give", { body: { email, plan: "pro", until: null }, cookie })).status, 200);
  await w.send("/api/change", { body: { id: "grant_x", email: "new@example.com", action: { type: "endFree" } }, cookie });
  assert.equal((await w.send("/api/change", { body: { id: "grant_x", email: "new@example.com", action: { type: "block" } }, cookie })).status, 409);
  assert.deepEqual(w.calls, [["change", "u7", { type: "free", plan: "pro", until: null }], ["give", "new@example.com", "pro", null], ["cancel", "new@example.com"]]);
});

test("customers get their email, and the list survives when emails are down", async () => {
  const w = world();
  assert.equal((await (await w.send("/api/customers")).json()).customers[0].email, "u1@example.com");
  w.env.USERS.byId = async () => {
    throw new Error("down");
  };
  assert.equal((await (await w.send("/api/customers")).json()).namesMissing, true);
});

test("the pages show customer text as text", () => {
  const evil = '<img src=x onerror="alert(1)">';
  const c = { id: "u1", uid: "u1", email: evil, plan: "pro", status: "active", hint: "<b>", created: clock / 1000, joined: 5, periodEnd: 9, freeUntil: null, free: false, customLimit: false, limit: 100, lifetime: false, ips: [evil], stripeCustomer: '"><b>', usage: { today: 90, total: 90, since: "2027-01-15", days: [{ day: "2027-01-15", count: 90 }] } };
  const entry = { id: "u1", email: evil, why: evil, at: clock, state: "done", action: { type: evil } };
  const menu = Object.fromEntries(["free", "endFree", "limit", "ips", "replaceKey", "block", "unblock", "delete"].map((type) => [type, { icon: "key", name: type, hint: () => "" }]));
  const pages = [overview({ customers: [c], now: clock }), customers(), list([c], "All", ""), list([c], "Near limit", "<b>"), customer(c, [entry], menu), history([entry])];
  for (const html of pages) assert.doesNotMatch(html, /<img|<b>[^\d]|<b><|style=|onerror="/);
  assert.match(list([c], "Late", ""), /No customer found/);
  assert.deepEqual(actions({ ...c, status: "waiting" }), ["endFree"]);
  for (const status of ["ended", "nokey"]) assert.deepEqual(actions({ ...c, uid: null, status }), []);
  assert.deepEqual(actions({ ...c, uid: null, status: "blocked", free: true }), ["free", "endFree", "limit", "unblock"]);
});
