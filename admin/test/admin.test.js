import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { afterEach, beforeEach, test } from "node:test";
import { resetKeys } from "../access.js";
import worker, { Ledger } from "../index.js";
import { actions, customer, customers, errorText, history, list, overview } from "../public/view.js";
import { encode, matchingStep } from "../totp.js";

const CLIENT = "client-1.apps.googleusercontent.com";
const CERTS = "https://www.googleapis.com/oauth2/v3/certs";
const NONCE = "a".repeat(64);
const SEEDED = "b".repeat(64);
const HOURS_8 = 8 * 3_600_000;
const HOST = "https://admin.gheymatapp.com";
const SECRET = encode(new TextEncoder().encode("12345678901234567890"));
const RSA = { name: "RSASSA-PKCS1-v1_5", modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: "SHA-256" };
const pair = await crypto.subtle.generateKey(RSA, true, ["sign", "verify"]);
const other = await crypto.subtle.generateKey(RSA, true, ["sign", "verify"]);
const jwk = { ...(await crypto.subtle.exportKey("jwk", pair.publicKey)), kid: "k1" };
const real = { fetch: globalThis.fetch, now: Date.now, error: console.error };
let clock;

const b64 = (value) => Buffer.from(value).toString("base64url");

const sha = (value) => createHash("sha256").update(value).digest("hex");
const printOf = (env) => sha([env.GOOGLE_CLIENT_ID, env.ADMIN_EMAIL, env.TOTP_SECRET].join("\n"));
const sealed = (value, env) => value + sha(`${value}\n${printOf(env)}`);
const nonceCookie = `__Host-nonce=${NONCE}`;

async function token(claims = {}, { key = pair.privateKey, header = {} } = {}) {
  const seconds = Math.floor(clock / 1000);
  const all = { iss: "https://accounts.google.com", aud: CLIENT, email: "Owner@example.com", email_verified: true, sub: "owner-1", iat: seconds, exp: seconds + 3600, nonce: sha(NONCE), ...claims };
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
  const store = storage();
  const ledger = new Ledger({ storage: store });
  const calls = [];
  const answer = (name) => async (...args) => {
    calls.push([name, ...args]);
    return { ok: true };
  };
  const people = [{ id: "u1", uid: "u1", email: null, plan: "trial", status: "active", created: 5, ips: [], usage: null }];
  const env = {
    GOOGLE_CLIENT_ID: CLIENT,
    ADMIN_EMAIL: "owner@example.com",
    TOTP_SECRET: SECRET,
    LEDGER: { idFromName: (name) => name, get: () => ({ fetch: (url, init) => ledger.fetch(new Request(url, init)) }) },
    ASSETS: { fetch: async () => new Response("page", { headers: { "content-type": "text/html" } }) },
    API: {
      list: async () => ({ customers: people, truncated: false }),
      change: answer("change"),
      giveByEmail: answer("give"),
      cancelByEmail: answer("cancel"),
      twoStepOff: answer("twoStepOff"),
    },
    USERS: { byId: async (ids) => Object.fromEntries(ids.map((id) => [id, { email: `${id}@example.com`, joined: 7 }])), confirmed: async (email) => (email === "known@example.com" ? "u7" : null) },
    ...extra,
  };
  const seed = (cookie, who = "owner-1", until = clock + HOURS_8) => store.put(`signin:${sha(cookie)}`, { who, print: printOf(env), until });
  const seeded = sealed(SEEDED, env);
  seed(seeded);
  const send = async (path, { body, cookie, session = true, headers = {}, method } = {}) => {
    const cookies = [session ? `__Host-session=${seeded}` : null, cookie].filter(Boolean).join("; ");
    return worker.fetch(
      new Request(HOST + path, {
        method: method ?? (body === undefined ? "GET" : "POST"),
        headers: {
          ...(body === undefined ? {} : { origin: HOST, "content-type": "application/json" }),
          ...(cookies ? { cookie: cookies } : {}),
          ...headers,
        },
        ...(body === undefined ? {} : { body: typeof body === "string" ? body : JSON.stringify(body) }),
      }),
      env,
    );
  };
  const unlock = async (options) => send("/api/unlock", { body: { code: await code() }, ...options });
  const cookie = async () => (await unlock()).headers.get("set-cookie").split(";")[0];
  const entries = async () => (await (await send("/api/history")).json()).entries;
  const signIn = async ({ credential, code: digits, ...options } = {}) =>
    send("/api/session", { body: { credential: credential === undefined ? await token() : credential, code: digits ?? (await code()) }, cookie: nonceCookie, session: false, ...options });
  const signins = async () => [...(await store.list({ prefix: "signin:" })).keys()];
  return { env, calls, store, seeded, seed, send, unlock, cookie, entries, signIn, signins };
}

const pairs = (response) => response.headers.getSetCookie().map((one) => one.split(";")[0]).join("; ");

async function code(at = clock) {
  const found = known.get(Math.floor(at / 30_000));
  if (!found) throw new Error("no code");
  return found;
}

const known = new Map();
async function learn(at) {
  const { createHmac } = await import("node:crypto");
  const step = Math.floor(at / 30_000);
  const counter = Buffer.alloc(8);
  counter.writeBigUInt64BE(BigInt(step));
  const mac = createHmac("sha1", "12345678901234567890").update(counter).digest();
  const value = mac.readUInt32BE(mac[19] & 15) & 0x7fffffff;
  const text = String(value % 1_000_000).padStart(6, "0");
  known.set(step, text);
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
    assert.equal(url, CERTS);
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

async function badTokens() {
  const good = await token();
  const [head, claims, sign] = good.split(".");
  const seconds = clock / 1000;
  const swapped = b64(JSON.stringify({ ...JSON.parse(Buffer.from(claims, "base64url")), sub: "intruder" }));
  const long = await token({ pad: "x".repeat(2200) });
  assert.ok(long.length > 3500 && long.length < 3900, String(long.length));
  const changed = [
    { email: "someone@example.com" },
    { email: undefined },
    { email_verified: false },
    { email_verified: undefined },
    { email_verified: "true" },
    { aud: "other" },
    { aud: [CLIENT] },
    { azp: "other-client" },
    { iss: "https://evil.example" },
    { nonce: sha("c".repeat(64)) },
    { nonce: NONCE },
    { nonce: undefined },
    { exp: seconds - 1 },
    { exp: undefined },
    { iat: seconds - 601 },
    { iat: undefined },
    { iat: seconds + 61 },
    { sub: "" },
    { sub: undefined },
  ];
  return [
    null,
    123,
    "",
    "x",
    "a.b.c",
    `${b64(JSON.stringify({ alg: "none", kid: "k1" }))}.${claims}.`,
    `${head}.${swapped}.${sign}`,
    `${good}.x`,
    long,
    await token({}, { key: other.privateKey }),
    await token({}, { header: { kid: "k9" } }),
    ...(await Promise.all(changed.map((one) => token(one)))),
  ];
}

test("a bad Google token is refused, and never counts or uses the code", async () => {
  const w = world();
  for (const [index, credential] of (await badTokens()).entries()) {
    for (let i = 0; i < 10; i++) {
      const answer = await w.signIn({ credential });
      assert.deepEqual([index, answer.status, await answer.json()], [index, 403, { error: "wrong_account" }]);
      assert.deepEqual(answer.headers.getSetCookie(), []);
    }
  }
  assert.equal(await w.store.get("tries"), undefined);
  assert.equal(await w.store.get("step"), undefined);
  assert.equal((await w.signins()).length, 1);
  assert.equal((await w.signIn()).status, 200);
});

test("signing in starts at Google with a one-time nonce and ends in a change", async () => {
  const w = world();
  const begun = await w.send("/signin/start", { session: false });
  assert.equal(begun.status, 302);
  const [first] = begun.headers.getSetCookie();
  assert.match(first, /^__Host-nonce=[a-f0-9]{64}; Path=\/; Max-Age=600; Secure; HttpOnly; SameSite=Strict$/);
  const nonce = first.split(";")[0];
  const target = new URL(begun.headers.get("location"));
  assert.equal(target.origin + target.pathname, "https://accounts.google.com/o/oauth2/v2/auth");
  const hashed = sha(nonce.split("=")[1]);
  assert.deepEqual([...target.searchParams], [["client_id", CLIENT], ["redirect_uri", `${HOST}/signin`], ["response_type", "id_token"], ["scope", "openid email"], ["prompt", "select_account"], ["nonce", hashed]]);
  const signed = await w.signIn({ credential: await token({ nonce: hashed }), cookie: nonce });
  assert.deepEqual([signed.status, await signed.json()], [200, { ok: true }]);
  const [session, unlock, cleared] = signed.headers.getSetCookie();
  assert.match(session, /^__Host-session=[a-f0-9]{128}; Path=\/; Max-Age=28800; Secure; HttpOnly; SameSite=Lax$/);
  assert.match(unlock, /^__Host-unlock=[a-f0-9]{64}; Path=\/; Max-Age=600; Secure; HttpOnly; SameSite=Strict$/);
  assert.equal(cleared, "__Host-nonce=; Path=/; Max-Age=0; Secure; HttpOnly; SameSite=Strict");
  const change = await w.send("/api/change", { body: { id: "u1", action: { type: "block" } }, cookie: pairs(signed), session: false });
  assert.equal(change.status, 200);
  assert.deepEqual(w.calls, [["change", "u1", { type: "block" }]]);
});

test("the second Google issuer name is accepted too", async () => {
  const w = world();
  assert.equal((await w.signIn({ credential: await token({ iss: "accounts.google.com" }) })).status, 200);
});

test("without the nonce cookie, sign-in starts again", async () => {
  const w = world();
  const values = [undefined, "", "a".repeat(63), "a".repeat(65), "A".repeat(64), "g".repeat(64)];
  for (const value of values) {
    const answer = await w.signIn({ cookie: value === undefined ? undefined : `__Host-nonce=${value}` });
    assert.deepEqual([answer.status, await answer.json()], [403, { error: "start_again" }]);
  }
  assert.equal(await w.store.get("step"), undefined);
  assert.equal(await w.store.get("tries"), undefined);
});

test("the right Google account with a wrong code gets no session and reads nothing", async () => {
  const w = world();
  let reads = 0;
  w.env.API.list = async () => {
    reads += 1;
    return { customers: [], truncated: false };
  };
  const answer = await w.signIn({ code: "x" });
  assert.deepEqual([answer.status, (await answer.json()).error], [403, "wrong_code"]);
  assert.deepEqual(answer.headers.getSetCookie(), []);
  assert.equal((await w.signins()).length, 1);
  for (const path of ["/api/customers", "/api/history"]) assert.equal((await w.send(path, { session: false, cookie: pairs(answer) })).status, 401);
  assert.equal(reads, 0);
});

test("wrong codes at sign-in lock, and the lock shows in the history", async () => {
  const w = world();
  for (let i = 0; i < 5; i++) assert.equal((await w.signIn({ code: "x" })).status, 403);
  const locked = await w.signIn();
  assert.deepEqual([locked.status, (await locked.json()).error], [429, "locked"]);
  assert.deepEqual(locked.headers.getSetCookie(), []);
  assert.equal((await w.signins()).length, 1);
  assert.deepEqual((await w.entries()).map((e) => e.action.type), ["locked"]);
});

test("a used code cannot sign in again", async () => {
  const signedFirst = world();
  assert.equal((await signedFirst.signIn()).status, 200);
  const unlockedFirst = world();
  assert.equal((await unlockedFirst.unlock()).status, 200);
  for (const w of [signedFirst, unlockedFirst]) {
    const again = await w.signIn();
    assert.deepEqual([again.status, (await again.json()).error], [403, "wrong_code"]);
  }
});

test("a session ends after eight hours", async () => {
  const w = world();
  const cookie = pairs(await w.signIn());
  clock += HOURS_8 - 1;
  assert.equal((await w.send("/api/customers", { cookie, session: false })).status, 200);
  clock += 1;
  assert.equal((await w.send("/api/customers", { cookie, session: false })).status, 401);
});

test("signing out ends every session", async () => {
  const w = world();
  const cookie = pairs(await w.signIn());
  const out = await w.send("/api/signout", { body: {}, cookie, session: false });
  assert.equal(out.status, 200);
  assert.deepEqual(out.headers.getSetCookie(), ["__Host-session=; Path=/; Max-Age=0; Secure; HttpOnly; SameSite=Lax", "__Host-unlock=; Path=/; Max-Age=0; Secure; HttpOnly; SameSite=Strict"]);
  assert.equal((await w.send("/api/customers", { cookie, session: false })).status, 401);
  assert.equal((await w.send("/api/customers")).status, 401);
  assert.deepEqual(await w.signins(), []);
  assert.equal(await w.store.get("session"), undefined);
});

test("a changed setting ends the session", async () => {
  for (const [key, value] of [["TOTP_SECRET", encode(new TextEncoder().encode("09876543210987654321"))], ["ADMIN_EMAIL", "new@example.com"], ["GOOGLE_CLIENT_ID", "client-2"]]) {
    const w = world();
    assert.equal((await w.send("/api/customers")).status, 200);
    w.env[key] = value;
    assert.equal((await w.send("/api/customers")).status, 401);
  }
});

test("without a session only the sign-in files are served", async () => {
  const w = world();
  const served = [];
  w.env.ASSETS.fetch = async (request) => {
    served.push(new URL(request.url).pathname);
    return new Response("page");
  };
  const open = ["/signin", "/signin.js", "/styles.css", "/api.css", "/admin.css", "/img/icon-96.png", "/fonts/lexend-latin.woff2", "/fonts/lexend-latin-ext.woff2"];
  for (const path of open) assert.equal((await w.send(path, { session: false })).status, 200);
  assert.deepEqual(served, open);
  const root = await w.send("/", { session: false });
  assert.deepEqual([root.status, root.headers.get("location")], [302, "/signin"]);
  const closed = ["/index.html", "/app.js", "/view.js", "/icons.js", "/signin.html", "/signin/", "/SIGNIN", "//signin", "/img/../app.js", "/%61pp.js", "/api/customers", "/api/history", "/api/none"];
  const cookies = [undefined, "__Host-session=guess", `__Host-session=${"c".repeat(64)}`, `__Host-session=${"c".repeat(128)}`];
  for (const cookie of cookies) {
    for (const path of closed) assert.deepEqual([path, (await w.send(path, { session: false, cookie })).status], [path, 401]);
    for (const path of ["/api/unlock", "/api/change", "/api/give", "/api/signout"]) assert.equal((await w.send(path, { body: {}, session: false, cookie })).status, 401);
  }
  assert.equal((await w.send("/signin", { method: "POST", session: false })).status, 401);
  assert.deepEqual(served, open);
  assert.deepEqual(w.calls, []);
  assert.equal((await w.send("/")).status, 200);
});

test("sign-in and sign-out need the right origin and JSON", async () => {
  const w = world();
  const body = { credential: await token(), code: await code() };
  for (const path of ["/api/session", "/api/signout"]) {
    const session = path === "/api/signout";
    for (const origin of ["https://evil.example", "null", ""]) assert.equal((await w.send(path, { body, cookie: nonceCookie, session, headers: { origin } })).status, 403);
    assert.equal((await w.send(path, { body, cookie: nonceCookie, session, headers: { "content-type": "text/plain" } })).status, 415);
    assert.equal((await w.send(path, { body: "[]", cookie: nonceCookie, session })).status, 400);
  }
  assert.equal(await w.store.get("step"), undefined);
  assert.equal((await w.signins()).length, 1);
});

test("a made-up session cookie never reaches the storage", async () => {
  const w = world();
  w.env.LEDGER.get = () => assert.fail("asked the storage");
  assert.equal((await w.send("/api/customers", { session: false, cookie: `__Host-session=${"c".repeat(128)}` })).status, 401);
});

test("the first Google account that signs in stays the only one until a new setup", async () => {
  const w = world();
  assert.equal((await w.signIn()).status, 200);
  clock += 60_000;
  await learn(clock);
  const swapped = await w.signIn({ credential: await token({ sub: "owner-2" }) });
  assert.deepEqual([swapped.status, await swapped.json()], [403, { error: "wrong_account" }]);
  w.env.ADMIN_EMAIL = "Owner@Example.com";
  assert.equal((await w.signIn({ credential: await token({ sub: "owner-2" }) })).status, 200);
});

test("a new setup clears the lock", async () => {
  const w = world();
  for (let i = 0; i < 5; i++) await w.signIn({ code: "x" });
  assert.equal((await w.signIn()).status, 429);
  w.env.ADMIN_EMAIL = "Owner@Example.com";
  assert.equal((await w.signIn()).status, 200);
});

test("a huge body is not read to the end", async () => {
  const w = world();
  let pulled = 0;
  const endless = new ReadableStream({
    pull(controller) {
      pulled += 1;
      controller.enqueue(new Uint8Array(1024));
    },
  });
  const headers = { origin: HOST, "content-type": "application/json", cookie: nonceCookie };
  const request = new Request(`${HOST}/api/session`, { method: "POST", headers, body: endless, duplex: "half" });
  assert.equal((await worker.fetch(request, w.env)).status, 400);
  assert.ok(pulled < 10);
});

test("two devices can be signed in at once", async () => {
  const w = world();
  const phone = pairs(await w.signIn());
  clock += 60_000;
  await learn(clock);
  const laptop = pairs(await w.signIn());
  assert.notEqual(phone, laptop);
  for (const cookie of [phone, laptop]) assert.equal((await w.send("/api/customers", { cookie, session: false })).status, 200);
});

test("opening a session removes the expired ones", async () => {
  const w = world();
  w.seed("old", "owner-1", clock - 1);
  w.seed("ending", "owner-1", clock);
  assert.equal((await w.signIn()).status, 200);
  const left = await w.signins();
  assert.equal(left.length, 2);
  assert.ok(left.includes(`signin:${sha(w.seeded)}`));
  assert.ok(!left.includes(`signin:${sha("old")}`) && !left.includes(`signin:${sha("ending")}`));
});

test("a missing setting closes everything", async () => {
  for (const key of ["GOOGLE_CLIENT_ID", "ADMIN_EMAIL", "TOTP_SECRET"]) {
    const w = world({ [key]: "" });
    for (const path of ["/", "/signin", "/signin.js", "/signin/start"]) assert.equal((await w.send(path)).status, 503);
    assert.equal((await w.signIn()).status, 503);
  }
});

test("every answer carries the safety headers", async () => {
  const { send } = world();
  for (const answer of [await send("/"), await send("/", { session: false }), await send("/signin/start"), await send("/api/customers"), await send("/api/none")]) {
    assert.match(answer.headers.get("content-security-policy"), /default-src 'none'.*frame-ancestors 'none'/);
    assert.equal(answer.headers.get("cache-control"), "no-store");
  }
});

test("changes need the code, the right origin, JSON and a small body", async () => {
  const { env, send, cookie, calls, seed } = world();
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
  const second = sealed("d".repeat(64), env);
  seed(second, "owner-2");
  assert.equal((await send("/api/change", { body, cookie: `__Host-session=${second}; ${open}`, session: false })).status, 403);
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

test("a name stays with the email, is searchable and goes with the customer", async () => {
  const w = world();
  const cookie = await w.cookie();
  const change = (action, extra = {}) => w.send("/api/change", { body: { id: "u1", action, ...extra }, cookie });
  const first = async () => (await (await w.send("/api/customers")).json()).customers[0];
  assert.equal((await w.send("/api/change", { body: { id: "u1", action: { type: "name", name: "Sara" } } })).status, 403);
  assert.equal((await first()).name, null);
  assert.equal((await change({ type: "name", name: `  Sara ${"x".repeat(80)}` })).status, 200);
  assert.equal((await first()).name.length, 60);
  assert.equal(list([{ ...(await first()), limit: 5, usage: null }], "All", "sara").includes("u1@example.com"), true);
  assert.deepEqual(w.calls, []);
  assert.doesNotMatch(JSON.stringify(await w.entries()), /Sara/);
  assert.equal((await change({ type: "name", name: " " })).status, 200);
  assert.equal((await first()).name, null);
  await change({ type: "name", name: "Sara" });
  await change({ type: "delete" }, { confirm: "u1@example.com" });
  assert.equal((await first()).name, null);
});

test("a failed email lookup never saves or shows a name on the wrong customer", async () => {
  const w = world();
  const cookie = await w.cookie();
  await w.store.put("name:other@example.com", { name: "Other", seen: clock });
  w.env.API.list = async () => ({ customers: [{ id: "u1", uid: "u1", email: "other@example.com", ips: [] }], truncated: false });
  w.env.USERS.byId = async () => {
    throw new Error("down");
  };
  assert.equal((await (await w.send("/api/customers")).json()).customers[0].name, null);
  const answer = await w.send("/api/change", { body: { id: "u1", email: "other@example.com", action: { type: "name", name: "Sara" } }, cookie });
  assert.equal(answer.status, 502);
  assert.equal((await w.store.get("name:other@example.com")).name, "Other");
  assert.equal(await w.store.get("name:u1"), undefined);
});

test("deleting a customer removes a name kept under a mixed case id", async () => {
  const w = world();
  const cookie = await w.cookie();
  await w.store.put("name:abc", { name: "Sara", seen: clock });
  await w.store.put("name:abc@example.com", { name: "Sara", seen: clock });
  assert.equal((await w.send("/api/change", { body: { id: "AbC", action: { type: "delete" }, confirm: "abc@example.com" }, cookie })).status, 200);
  assert.deepEqual([...(await w.store.list({ prefix: "name:" })).keys()], []);
});

test("a name given with free access waits for the person", async () => {
  const w = world();
  const cookie = await w.cookie();
  w.env.API.list = async () => ({ customers: [{ id: "grant_x", uid: null, email: "new@example.com", ips: [] }], truncated: false });
  await w.send("/api/give", { body: { email: "New@example.com", name: "Omid", plan: "pro", until: null }, cookie });
  const names = async () => (await (await w.send("/api/customers")).json()).customers.map((one) => one.name);
  assert.deepEqual(await names(), ["Omid"]);
  w.env.API.list = async () => ({ customers: [{ id: "u9", uid: "u9", email: null, ips: [] }], truncated: false });
  w.env.USERS.byId = async () => ({ u9: { email: "new@example.com", joined: 7 } });
  assert.deepEqual(await names(), ["Omid"]);
});

test("names of people who are gone end after 30 days, but not from an incomplete list", async () => {
  const w = world();
  const stored = async () => [...(await w.store.list({ prefix: "name:" })).keys()];
  const reload = async () => {
    w.seed(w.seeded);
    await w.send("/api/customers");
  };
  await w.store.put("name:gone@example.com", { name: "Old", seen: clock });
  await w.store.put("name:u1@example.com", { name: "Sara", seen: clock });
  clock += 31 * 86_400_000;
  const { list: whole } = w.env.API;
  w.env.API.list = async () => ({ ...(await whole()), truncated: true });
  await reload();
  assert.equal((await stored()).length, 2);
  w.env.API.list = whole;
  await reload();
  assert.deepEqual(await stored(), ["name:u1@example.com"]);
});

test("the pages show customer text as text", () => {
  const evil = '<img src=x onerror="alert(1)">';
  const c = { id: "u1", uid: "u1", email: evil, name: evil, plan: "pro", status: "active", hint: "<b>", created: clock / 1000, joined: 5, periodEnd: 9, freeUntil: null, free: false, customLimit: false, limit: 100, lifetime: false, ips: [evil], stripeCustomer: '"><b>', usage: { today: 90, total: 90, since: "2027-01-15", days: [{ day: "2027-01-15", count: 90 }] } };
  const entry = { id: "u1", email: evil, why: evil, at: clock, state: "done", action: { type: evil } };
  const menu = Object.fromEntries(["name", "free", "endFree", "limit", "ips", "replaceKey", "block", "unblock", "twoStepOff", "delete"].map((type) => [type, { icon: "key", name: type, hint: (one) => (type === "name" ? one.name : "") }]));
  const pages = [overview({ customers: [c], now: clock }), customers(), list([c], "All", ""), list([c], "Near limit", "<b>"), customer(c, [entry], menu), history([entry])];
  for (const html of pages) assert.doesNotMatch(html, /<img|<b>[^\d]|<b><|style=|onerror="/);
  assert.match(list([c], "Late", ""), /No customer found/);
  assert.deepEqual(actions({ ...c, status: "waiting" }), ["name", "endFree"]);
  for (const status of ["ended", "nokey"]) assert.deepEqual(actions({ ...c, uid: null, status }), ["name"]);
  assert.deepEqual(actions({ ...c, uid: null, status: "blocked", free: true }), ["name", "free", "endFree", "limit", "unblock"]);
});

const off = (w, cookie, body) => w.send("/api/change", { body: { action: { type: "twoStepOff" }, ...body }, cookie });

test("turning off two-step needs the code and compares the typed address, not the sign-in one", async () => {
  const w = world();
  assert.equal((await off(w, undefined, { id: "u1", confirm: "old@example.com" })).status, 403);
  const cookie = await w.cookie();
  assert.equal((await off(w, cookie, { id: "u1", email: "u1@example.com", confirm: " old@example.com ", why: "lost phone" })).status, 200);
  assert.deepEqual(w.calls, [["twoStepOff", "u1", "old@example.com"]]);
  const [entry] = await w.entries();
  assert.deepEqual([entry.id, entry.email, entry.action.type, entry.state, entry.why], ["u1", "u1@example.com", "twoStepOff", "done", "lost phone"]);
});

test("a different address is refused with the stored one, and the history says it failed", async () => {
  const w = world();
  const cookie = await w.cookie();
  w.env.API.twoStepOff = async () => ({ ok: false, status: 409, error: "email_changed", email: "stored@example.com" });
  const answer = await off(w, cookie, { id: "u1", confirm: "other@example.com" });
  assert.deepEqual([answer.status, await answer.json()], [409, { error: "email_changed", email: "stored@example.com" }]);
  assert.equal((await w.entries())[0].state, "failed");
});

test("without a listed customer the account is found by the searched email", async () => {
  const w = world();
  const cookie = await w.cookie();
  assert.equal((await off(w, cookie, { id: "", email: "known@example.com", confirm: "stored@example.com" })).status, 200);
  assert.deepEqual(w.calls, [["twoStepOff", "u7", "stored@example.com"]]);
  const unknown = await off(w, cookie, { id: "", email: "new@example.com", confirm: "new@example.com" });
  assert.deepEqual([unknown.status, (await unknown.json()).error], [404, "no_account"]);
  w.env.USERS.confirmed = async () => {
    throw new Error("down");
  };
  const down = await off(w, cookie, { id: "", email: "known@example.com", confirm: "known@example.com" });
  assert.deepEqual([down.status, (await down.json()).error], [502, "no_email"]);
  assert.equal(w.calls.length, 1);
});

test("a key without an account and a waiting customer are refused, as is a missing address", async () => {
  const w = world();
  const cookie = await w.cookie();
  for (const id of ["sub_1", "grant_x"]) assert.equal((await off(w, cookie, { id, confirm: "a@example.com" })).status, 409);
  assert.equal((await off(w, cookie, { id: "u1", confirm: "  " })).status, 400);
  assert.deepEqual(w.calls, []);
});

test("only customers with an account get the two-step action", () => {
  assert.ok(actions({ uid: "u1", status: "active", limit: 5 }).includes("twoStepOff"));
  assert.ok(actions({ uid: "u1", status: "ended" }).includes("twoStepOff"));
  assert.ok(!actions({ uid: null, status: "active", limit: 5 }).includes("twoStepOff"));
  assert.ok(!actions({ uid: null, status: "waiting" }).includes("twoStepOff"));
});

test("a search for a complete email that finds nobody offers to turn two-step off", () => {
  const known = [{ id: "u1", uid: "u1", email: "a@example.com", status: "active", ips: [] }];
  assert.match(list(known, "All", " gone@example.com "), /No customer found.*data-two-step/s);
  assert.doesNotMatch(list(known, "All", "gone"), /data-two-step/);
  assert.doesNotMatch(list(known, "All", "gone@example"), /data-two-step/);
  assert.doesNotMatch(list(known, "Paid", "a@example.com"), /data-two-step/);
  assert.doesNotMatch(list(known, "All", '<img/src=x>@b.co'), /<img/);
});

test("the mismatch message names the stored address, and the history names the action", () => {
  assert.match(errorText({ code: "email_changed", email: "a$&b@example.com" }), /a\$&b@example\.com.*only on a message from/i);
  assert.match(errorText({ code: "not_on" }), /not on/);
  assert.match(errorText({ code: "no_account" }), /account/);
  assert.match(errorText({ code: "boom" }), /did not work/);
  assert.match(history([{ id: "u1", email: "a@example.com", action: { type: "twoStepOff" }, at: clock, state: "done" }]), /Two-step sign-in turned off/);
});
