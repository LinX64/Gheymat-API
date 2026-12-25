import { accountOperation } from "../src/accounts";
import { LOCK_TTL_MS, callAccountOp, callRecover, callSync, callTrialKeyOp } from "../src/claim";
import { CLEAR_AFTER_MS } from "../src/daily";
import { GoogleKeys } from "../src/firebase";
import { handle } from "../src/index";
import { sha256Hex } from "../src/keys";
import { api, FORECAST, failPutOnce, type fakeNamespace, feedFetch, HISTORY, LATEST, makeDeps, makeEnv, NOW, provision, stubFetch } from "./helpers";
import { afterEach, describe, expect, it, vi } from "vitest";

afterEach(() => vi.unstubAllGlobals());

const PROJECT = "gheymat-6508d";
const ORIGIN = "https://gheymatapp.com";
const b64 = (value: string | Uint8Array) => Buffer.from(value).toString("base64url");
const NONCE = "A".repeat(43);

async function signer() {
  const pair = (await crypto.subtle.generateKey(
    { name: "RSASSA-PKCS1-v1_5", modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: "SHA-256" },
    true,
    ["sign", "verify"],
  )) as CryptoKeyPair;
  const jwk: JsonWebKey & { kid: string } = { ...(await crypto.subtle.exportKey("jwk", pair.publicKey) as JsonWebKey), kid: "k1", alg: "RS256", use: "sig" };
  return { privateKey: pair.privateKey, jwk };
}

async function mint(privateKey: CryptoKey, claims: Record<string, unknown>) {
  const head = b64(JSON.stringify({ alg: "RS256", kid: "k1" }));
  const body = b64(JSON.stringify(claims));
  const sig = await crypto.subtle.sign("RSASSA-PKCS1-v1_5", privateKey, new TextEncoder().encode(`${head}.${body}`));
  return `${head}.${body}.${b64(new Uint8Array(sig))}`;
}

const feed = () =>
  feedFetch({
    "v1/latest": { doc: LATEST },
    "v1/history/usd": { doc: HISTORY },
    "v1/ai/forecast/usd": { doc: FORECAST },
  });

const ACTIVE_SUB_1 = { id: "sub_1", status: "active", current_period_end: 1_800_000_000, items: { data: [{ price: { id: "price_pro" } }] } };
const stripeRoutes: Record<string, unknown> = {
  "/v1/customers/cus_1": { email: "a@example.com" },
  "/v1/subscriptions/sub_1": ACTIVE_SUB_1,
  "/v1/subscriptions/sub_2": { id: "sub_2", status: "active", items: { data: [{ price: { id: "price_pro" } }] } },
  "/v1/billing_portal/sessions": { url: "https://billing.stripe.test/session" },
  "/v1/checkout/sessions": { id: "cs_test_abcdefgh", url: "https://checkout.stripe.test/c" },
};

function stripe(url: string): Response | null {
  const { hostname, pathname } = new URL(url);
  if (hostname !== "api.stripe.com") return null;
  const body = stripeRoutes[pathname];
  return body === undefined ? new Response("missing", { status: 404 }) : new Response(JSON.stringify(body));
}

async function accountSetup(overrides: Record<string, string> = {}) {
  const s = await signer();
  const env = makeEnv({ ACCOUNTS: "on", FIREBASE_PROJECT: PROJECT, ...overrides });
  const deps = { ...makeDeps(), keys: new GoogleKeys(async () => new Response(JSON.stringify({ keys: [s.jwk] }), { headers: { "cache-control": "max-age=3600" } })) };
  const calls = stubFetch([feed(), stripe]);
  const as = (uid = "uid-1", email = "a@example.com", extra: Record<string, unknown> = {}) =>
    mint(s.privateKey, {
      aud: PROJECT,
      iss: `https://securetoken.google.com/${PROJECT}`,
      sub: uid,
      email,
      email_verified: true,
      iat: Math.floor(NOW / 1000) - 10,
      auth_time: Math.floor(NOW / 1000) - 10,
      exp: Math.floor(NOW / 1000) + 3000,
      ...extra,
    });
  return { env, deps, calls, as };
}

type Env = Awaited<ReturnType<typeof accountSetup>>["env"];
type Deps = Awaited<ReturnType<typeof accountSetup>>["deps"];

function call(env: Env, deps: Deps, method: string, path: string, token?: string, body?: unknown, ip = "203.0.113.4") {
  const headers: Record<string, string> = { origin: ORIGIN, "cf-connecting-ip": ip };
  if (token) headers.authorization = `Bearer ${token}`;
  if (body !== undefined) headers["content-type"] = "application/json";
  return handle(
    new Request(`https://data.test/v1${path}`, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) }),
    env,
    deps,
  );
}

async function expectError(res: Response, status: number, error: string) {
  expect([res.status, await res.json()]).toEqual([status, { error }]);
}

async function trialKey(env: Env, deps: Deps, token: string): Promise<string> {
  const res = await call(env, deps, "POST", "/account/trial", token);
  return ((await res.json()) as { key: string }).key;
}

describe("account routes while switched off", () => {
  it("answer 404 with CORS and leave data keys unchanged", async () => {
    const env = makeEnv();
    const deps = makeDeps();
    const res = await call(env, deps, "GET", "/account", "x");
    await expectError(res, 404, "not_found");
    await expectError(await handle(new Request("https://data.test/v1/account"), env, deps), 404, "not_found");
    expect(res.headers.get("access-control-allow-origin")).toBe(ORIGIN);
    const cors = await handle(new Request("https://data.test/v1/account", { method: "OPTIONS", headers: { origin: ORIGIN } }), env, deps);
    expect(cors.status).toBe(204);
  });

  it("ignore an account token at checkout and never require one", async () => {
    const s = await signer();
    const env = makeEnv();
    const deps = { ...makeDeps(), keys: new GoogleKeys(async () => new Response("{}", { status: 500 })) };
    const calls = stubFetch([stripe]);
    const res = await handle(
      new Request("https://data.test/v1/checkout", {
        method: "POST",
        headers: { origin: ORIGIN, authorization: `Bearer ${await mint(s.privateKey, { sub: "x" })}`, "content-type": "application/json", "cf-connecting-ip": "203.0.113.4" },
        body: JSON.stringify({ email: "other@example.com", tier: "pro", nonce: NONCE }),
      }),
      env,
      deps,
    );
    expect(res.status).toBe(200);
    const form = new URLSearchParams(String(calls.find((c) => c.url.endsWith("/v1/checkout/sessions"))?.init?.body));
    expect(form.get("customer_email")).toBe("other@example.com");
    expect(form.get("metadata[uid]")).toBeNull();
    expect(form.get("cancel_url")).toBe(`${ORIGIN}/api`);
    const required = makeEnv({ ACCOUNT_REQUIRED: "on" });
    expect((await handle(new Request("https://data.test/v1/checkout", { method: "POST", headers: { origin: ORIGIN } }), required, deps)).status).toBe(400);
  });
});

describe("account routes", () => {
  it("refuse other origins, missing or bad tokens and unverified emails", async () => {
    const { env, deps, as } = await accountSetup();
    const noOrigin = await handle(new Request("https://data.test/v1/account"), env, deps);
    await expectError(noOrigin, 403, "forbidden_origin");
    await expectError(await call(env, deps, "GET", "/account"), 401, "invalid_token");
    await expectError(await call(env, deps, "GET", "/account", "garbage"), 401, "invalid_token");
    await expectError(await call(env, deps, "GET", "/account", await as("uid-2", "b@example.com", { email_verified: false })), 403, "email_not_verified");
    await expectError(await call(env, deps, "GET", "/account/nothing", await as()), 404, "not_found");
  });

  it("shows an empty account, then one trial key per account and per normalised email", async () => {
    const { env, deps, as } = await accountSetup();
    const token = await as();
    const empty = await call(env, deps, "GET", "/account", token);
    expect(await empty.json()).toMatchObject({
      email: "a@example.com",
      plan: null,
      key: null,
      usage: null,
      trial: { limit: 5, used: 0, available: true },
      ips: [],
      yourIp: "203.0.113.4",
      canManageBilling: false,
    });
    const created = await call(env, deps, "POST", "/account/trial", token);
    expect(created.status).toBe(201);
    const key = ((await created.json()) as { key: string }).key;
    expect(key).toMatch(/^gdk_[A-Za-z0-9_-]{43}$/);
    await expectError(await call(env, deps, "POST", "/account/trial", token), 409, "already_linked");
    const view = await (await call(env, deps, "GET", "/account", token)).json();
    expect(view).toMatchObject({
      plan: { tier: "trial", status: "active", renewsAt: null, endsAt: null },
      key: { hint: key.slice(-4) },
      usage: { today: 0, limit: 5, resetsAt: null, total: 0 },
      trial: { used: 0, available: false },
    });
    expect(
      (await call(env, deps, "POST", "/account/trial", await as("uid-2", "a.b@gmail.com"))).status,
    ).toBe(201);
    await expectError(await call(env, deps, "POST", "/account/trial", await as("uid-3", "ab+promo@gmail.com")), 409, "trial_used");
  });

  it("gives a trial key five requests in total, even under concurrent calls", async () => {
    const { env, deps, as } = await accountSetup();
    const token = await as();
    const key = await trialKey(env, deps, token);
    const results = await Promise.all(Array.from({ length: 10 }, () => handle(api("/v1/rates", key), env, deps)));
    expect(results.map((r) => r.status).sort()).toEqual([200, 200, 200, 200, 200, 402, 402, 402, 402, 402]);
    const refused = results.find((r) => r.status === 402);
    expect(await refused?.json()).toEqual({ error: "trial_exhausted", plans: `${ORIGIN}/api` });
    const view = (await (await call(env, deps, "GET", "/account", token)).json()) as { usage: { total: number }; trial: { used: number } };
    expect(view.usage.total).toBe(5);
    expect(view.trial.used).toBe(5);
  });

  it("refuses other addresses once an IP list is set, and the account can always change it", async () => {
    const { env, deps, as } = await accountSetup();
    const token = await as();
    const key = await trialKey(env, deps, token);
    const put = await call(env, deps, "PUT", "/account/ips", token, { ips: ["198.51.100.0/24"] });
    expect(await put.json()).toMatchObject({ ips: ["198.51.100.0/24"], yourIp: "203.0.113.4" });
    await expectError(await handle(api("/v1/rates", key, { headers: { "cf-connecting-ip": "203.0.113.4" } }), env, deps), 403, "ip_not_allowed");
    expect((await handle(api("/v1/rates", key, { headers: { "cf-connecting-ip": "198.51.100.7" } }), env, deps)).status).toBe(200);
    expect((await call(env, deps, "PUT", "/account/ips", token, { ips: [] })).status).toBe(200);
    expect((await handle(api("/v1/rates", key, { headers: { "cf-connecting-ip": "203.0.113.4" } }), env, deps)).status).toBe(200);
    await expectError(await call(env, deps, "PUT", "/account/ips", token, { ips: ["0.0.0.0/8"] }), 400, "bad_request");
    await expectError(await call(env, deps, "PUT", "/account/ips", await as("uid-8", "h@example.com"), { ips: [] }), 409, "no_key");
  });

  it("replaces the key, keeps usage and the IP list, and stops the old key", async () => {
    const { env, deps, as } = await accountSetup();
    const token = await as();
    const old = await trialKey(env, deps, token);
    await handle(api("/v1/rates", old, { headers: { "cf-connecting-ip": "203.0.113.4" } }), env, deps);
    await call(env, deps, "PUT", "/account/ips", token, { ips: ["203.0.113.0/24"] });
    const rotated = await call(env, deps, "POST", "/account/key", token);
    expect(rotated.status).toBe(200);
    const fresh = ((await rotated.json()) as { key: string }).key;
    expect(fresh).not.toBe(old);
    await expectError(await handle(api("/v1/rates", old, { headers: { "cf-connecting-ip": "203.0.113.4" } }), env, deps), 403, "disabled_key");
    const second = await handle(api("/v1/rates", fresh, { headers: { "cf-connecting-ip": "203.0.113.4" } }), env, deps);
    expect([second.status, second.headers.get("x-ratelimit-remaining")]).toEqual([200, "3"]);
    expect(await (await call(env, deps, "GET", "/account", token)).json()).toMatchObject({ usage: { total: 2 }, ips: ["203.0.113.0/24"] });
    await expectError(await call(env, deps, "POST", "/account/key", await as("uid-5", "e@example.com")), 409, "no_key");
  });

  it("links a purchased key only when the Stripe customer email is the verified account email", async () => {
    const { env, deps, as } = await accountSetup();
    const { key } = await provision(env, "pro");
    await expectError(await call(env, deps, "POST", "/account/link", await as("uid-9", "b@example.com"), { key }), 403, "forbidden");
    await expectError(await call(env, deps, "POST", "/account/link", await as("uid-9", "b@example.com"), "not json"), 400, "bad_request");
    await expectError(await call(env, deps, "POST", "/account/link", await as("uid-9", "b@example.com"), { key: "nope" }), 400, "invalid_key");
    await expectError(await call(env, deps, "POST", "/account/link", await as("uid-9", "b@example.com"), { key: `gdk_${"b".repeat(43)}` }), 400, "invalid_key");
    const token = await as("uid-1", "a@example.com");
    const linked = await call(env, deps, "POST", "/account/link", token, { key });
    expect(linked.status).toBe(200);
    expect(await linked.json()).toMatchObject({
      plan: { tier: "pro", status: "active", renewsAt: expect.any(String) },
      canManageBilling: true,
    });
    expect(await (await call(env, deps, "POST", "/account/link", token, { key })).json()).toMatchObject({ key: { hint: key.slice(-4) } });
    await expectError(await call(env, deps, "POST", "/account/link", await as("uid-9", "a@example.com"), { key }), 409, "already_linked");
    const portal = await call(env, deps, "POST", "/account/billing", token);
    expect(await portal.json()).toEqual({ url: "https://billing.stripe.test/session" });
    await expectError(await call(env, deps, "POST", "/account/billing", await as("uid-5", "e@example.com")), 409, "no_key");
  });

  it("ties a checkout to the signed-in account and then claims it, replacing the trial", async () => {
    const { env, deps, as, calls } = await accountSetup();
    const token = await as();
    const trial = await trialKey(env, deps, token);
    const res = await handle(
      new Request("https://data.test/v1/checkout", {
        method: "POST",
        headers: { origin: ORIGIN, "content-type": "application/json", authorization: `Bearer ${token}`, "cf-connecting-ip": "203.0.113.4" },
        body: JSON.stringify({ email: "other@example.com", tier: "pro", nonce: NONCE }),
      }),
      env,
      deps,
    );
    expect(res.status).toBe(200);
    const form = new URLSearchParams(String(calls.find((c) => c.url.endsWith("/v1/checkout/sessions"))?.init?.body));
    expect(form.get("customer_email")).toBe("a@example.com");
    expect(form.get("metadata[uid]")).toBe("uid-1");
    expect(form.get("subscription_data[metadata][uid]")).toBe("uid-1");
    expect(form.get("cancel_url")).toBe(`${ORIGIN}/account`);
    stripeRoutes["/v1/checkout/sessions/cs_test_abcdefgh"] = {
      status: "complete",
      payment_status: "paid",
      customer: "cus_2",
      subscription: { id: "sub_2", status: "active" },
      metadata: { claim_hash: await sha256Hex(NONCE), tier: "pro", uid: "uid-1" },
    };
    const claimed = await handle(
      new Request("https://data.test/v1/checkout/claim", {
        method: "POST",
        headers: { origin: ORIGIN, "content-type": "application/json", "cf-connecting-ip": "203.0.113.4" },
        body: JSON.stringify({ session_id: "cs_test_abcdefgh", nonce: NONCE }),
      }),
      env,
      deps,
    );
    expect(claimed.status).toBe(200);
    expect(await claimed.json()).toMatchObject({ plan: "pro" });
    expect((await handle(api("/v1/rates", trial), env, deps)).status).toBe(403);
    expect(await (await call(env, deps, "GET", "/account", token)).json()).toMatchObject({ plan: { tier: "pro", status: "active" } });
    const again = await handle(
      new Request("https://data.test/v1/checkout", {
        method: "POST",
        headers: { origin: ORIGIN, "content-type": "application/json", authorization: `Bearer ${token}`, "cf-connecting-ip": "203.0.113.4" },
        body: JSON.stringify({ email: "other@example.com", tier: "pro", nonce: NONCE }),
      }),
      env,
      deps,
    );
    await expectError(again, 409, "already_linked");
    await expectError(await call(env, deps, "DELETE", "/account", token), 409, "subscription_active");
  });

  it("asks for a signed-in buyer when accounts are required and an email is unverified at checkout", async () => {
    const { env, deps, as } = await accountSetup({ ACCOUNT_REQUIRED: "on" });
    const body = JSON.stringify({ email: "other@example.com", tier: "starter", nonce: NONCE });
    const anonymous = await handle(new Request("https://data.test/v1/checkout", { method: "POST", headers: { origin: ORIGIN }, body }), env, deps);
    await expectError(anonymous, 401, "account_required");
    const unverified = await handle(
      new Request("https://data.test/v1/checkout", {
        method: "POST",
        headers: { origin: ORIGIN, authorization: `Bearer ${await as("uid-2", "b@example.com", { email_verified: false })}` },
        body,
      }),
      env,
      deps,
    );
    await expectError(unverified, 403, "email_not_verified");
  });
});

function checkout(env: Env, deps: Deps, token: string) {
  return handle(
    new Request("https://data.test/v1/checkout", {
      method: "POST",
      headers: { origin: ORIGIN, "content-type": "application/json", authorization: `Bearer ${token}`, "cf-connecting-ip": "203.0.113.4" },
      body: JSON.stringify({ email: "other@example.com", tier: "pro", nonce: NONCE }),
    }),
    env,
    deps,
  );
}

async function withSubscription(sub: Record<string, unknown>, run: () => Promise<void>) {
  stripeRoutes["/v1/subscriptions/sub_1"] = sub;
  try {
    await run();
  } finally {
    stripeRoutes["/v1/subscriptions/sub_1"] = ACTIVE_SUB_1;
  }
}

describe("account key changes", () => {
  it("keeps a cancelled subscription revoked when an IP change comes after the cancellation", async () => {
    const { env, deps, as } = await accountSetup();
    const { key, hash } = await provision(env, "pro");
    const token = await as("uid-1", "a@example.com");
    await call(env, deps, "POST", "/account/link", token, { key });
    await withSubscription({ id: "sub_1", status: "canceled", items: { data: [{ price: { id: "price_pro" } }] } }, async () => {
      await expectError(await call(env, deps, "PUT", "/account/ips", token, { ips: ["198.51.100.0/24"] }), 409, "no_key");
    });
    expect(JSON.parse(env.KEYS.data.get(`key:${hash}`) ?? "{}")).toMatchObject({ status: "revoked" });
    await expectError(await handle(api("/v1/rates", key), env, deps), 403, "disabled_key");
  });

  it("serialises two replacements so only the newest key keeps working", async () => {
    const { env, deps, as } = await accountSetup();
    const token = await as();
    await trialKey(env, deps, token);
    const [first, second] = await Promise.all([call(env, deps, "POST", "/account/key", token), call(env, deps, "POST", "/account/key", token)]);
    expect([first.status, second.status]).toEqual([200, 200]);
    const keys = [((await first.json()) as { key: string }).key, ((await second.json()) as { key: string }).key];
    const statuses = await Promise.all(keys.map(async (key) => (await handle(api("/v1/rates", key), env, deps)).status));
    expect(statuses.filter((status) => status === 200)).toHaveLength(1);
  });

  it("keeps the old key working when the replacement cannot be written, and the retry succeeds", async () => {
    const { env, deps, as } = await accountSetup();
    const token = await as();
    const old = await trialKey(env, deps, token);
    failPutOnce(env.KEYS, "key:");
    expect((await call(env, deps, "POST", "/account/key", token)).status).toBe(503);
    expect((await handle(api("/v1/rates", old), env, deps)).status).toBe(200);
    expect((await call(env, deps, "POST", "/account/key", token)).status).toBe(200);
    expect((await handle(api("/v1/rates", old), env, deps)).status).toBe(403);
  });

  it.each(["trial", "paid, at the mapping", "paid, at the old key"])("finishes a replacement whose later write fails once: %s", async (kind) => {
    const { env, deps, as } = await accountSetup();
    const token = await as("uid-1", "a@example.com");
    const old = kind === "trial" ? await trialKey(env, deps, token) : (await provision(env, "pro")).key;
    if (kind !== "trial") await call(env, deps, "POST", "/account/link", token, { key: old });
    failPutOnce(env.KEYS, kind === "paid, at the mapping" ? "sub:" : `key:${await sha256Hex(old)}`);
    const { key } = (await (await call(env, deps, "POST", "/account/key", token)).json()) as { key: string };
    expect((await handle(api("/v1/rates", key), env, deps)).status).toBe(200);
    expect((await handle(api("/v1/rates", old), env, deps)).status).toBe(403);
    expect(await (await call(env, deps, "GET", "/account", token)).json()).toMatchObject({ plan: { status: "active" }, key: { hint: key.slice(-4) } });
  });

  it("returns the new key and logs when the later writes keep failing, and the next change repairs it", async () => {
    const { env, deps, as } = await accountSetup();
    const { key: old } = await provision(env, "pro");
    const token = await as("uid-1", "a@example.com");
    await call(env, deps, "POST", "/account/link", token, { key: old });
    const log = vi.spyOn(console, "log").mockImplementation(() => undefined);
    const put = env.KEYS.put.bind(env.KEYS);
    const broken = vi.spyOn(env.KEYS, "put").mockImplementation(async (name, value, options) => {
      if (name.startsWith("sub:")) throw new Error("kv");
      return put(name, value, options);
    });
    const { key } = (await (await call(env, deps, "POST", "/account/key", token)).json()) as { key: string };
    expect((await handle(api("/v1/rates", key), env, deps)).status).toBe(200);
    expect(log).toHaveBeenCalledWith("key_change_unfinished subscription=sub_1");
    broken.mockRestore();
    log.mockRestore();
    expect((await call(env, deps, "PUT", "/account/ips", token, { ips: [] })).status).toBe(200);
    expect((await handle(api("/v1/rates", old), env, deps)).status).toBe(403);
    expect((await handle(api("/v1/rates", key), env, deps)).status).toBe(200);
  });

  it("refuses changes to a key the owner reissued away from the account", async () => {
    const { env, deps, as } = await accountSetup();
    const { key } = await provision(env, "pro");
    const token = await as("uid-1", "a@example.com");
    await call(env, deps, "POST", "/account/link", token, { key });
    const reissued = await provision(env, "pro");
    await expectError(await call(env, deps, "POST", "/account/key", token), 409, "no_key");
    await expectError(await call(env, deps, "PUT", "/account/ips", token, { ips: [] }), 409, "no_key");
    await expectError(await call(env, deps, "POST", "/account/billing", token), 409, "no_key");
    expect((await handle(api("/v1/rates", reissued.key), env, deps)).status).toBe(200);
  });

  it("never changes a paid key through the trial route", async () => {
    const { env, deps, as } = await accountSetup();
    const { key } = await provision(env, "pro");
    const token = await as("uid-1", "a@example.com");
    await call(env, deps, "POST", "/account/link", token, { key });
    const refused = await callTrialKeyOp(env.CLAIM, "uid-1", { type: "rotate", uid: "uid-1", hash: "n", hint: "nnnn", created: 1 });
    expect(refused).toEqual({ ok: false, status: 503, error: "data_unavailable" });
    expect((await handle(api("/v1/rates", key), env, deps)).status).toBe(200);
  });

  it("keeps the newest key when the claim of the first one is retried", async () => {
    const { env, deps, as } = await accountSetup();
    const { key: first, hash } = await provision(env, "pro");
    const token = await as("uid-1", "a@example.com");
    await call(env, deps, "POST", "/account/link", token, { key: first });
    const { key } = (await (await call(env, deps, "POST", "/account/key", token)).json()) as { key: string };
    await callSync(env.CLAIM, "sub_1", {
      hash,
      record: { plan: "pro", status: "active", stripeCustomer: "cus_1", stripeSubscription: "sub_1", created: 1, uid: "uid-1" },
    });
    expect((await handle(api("/v1/rates", key), env, deps)).status).toBe(200);
    expect((await handle(api("/v1/rates", first), env, deps)).status).toBe(403);
  });

  it("closes an open checkout before a second one and refuses when the first was paid", async () => {
    const { env, deps, as, calls } = await accountSetup();
    const token = await as("uid-7", "g@example.com");
    const session = "/v1/checkout/sessions/cs_test_abcdefgh";
    const expired = () => calls.filter((c) => c.url.endsWith(`${session}/expire`)).length;
    stripeRoutes[`${session}/expire`] = {};
    expect((await checkout(env, deps, token)).status).toBe(200);
    expect(expired()).toBe(0);
    stripeRoutes[session] = { status: "open" };
    expect((await checkout(env, deps, token)).status).toBe(200);
    expect(expired()).toBe(1);
    stripeRoutes[session] = { status: "complete", subscription: { id: "sub_9", status: "active" } };
    await expectError(await checkout(env, deps, token), 409, "already_linked");
    expect(expired()).toBe(2);
    stripeRoutes[session] = { status: "complete", subscription: { id: "sub_9", status: "canceled" } };
    expect((await checkout(env, deps, token)).status).toBe(200);
    delete stripeRoutes[session];
    expect((await checkout(env, deps, token)).status).toBe(200);
  });

  it("limits how often one account can change things", async () => {
    const { env, deps, as } = await accountSetup();
    const token = await as("uid-6", "f@example.com");
    for (let i = 0; i < 30; i++) await expectError(await call(env, deps, "POST", "/account/key", token), 409, "no_key");
    await expectError(await call(env, deps, "POST", "/account/key", token), 429, "too_many_requests");
    expect((await call(env, deps, "GET", "/account", token)).status).toBe(200);
  });

  it("frees the trial when its key cannot be written, so the retry works", async () => {
    const { env, deps, as } = await accountSetup();
    const token = await as();
    failPutOnce(env.KEYS, "key:");
    expect((await call(env, deps, "POST", "/account/trial", token)).status).toBe(503);
    expect((await call(env, deps, "POST", "/account/trial", token)).status).toBe(201);
  });

  it("links a purchased key after the free trial and revokes the trial key", async () => {
    const { env, deps, as } = await accountSetup();
    const { key } = await provision(env, "pro");
    const token = await as("uid-1", "a@example.com");
    const trial = await trialKey(env, deps, token);
    const linked = await call(env, deps, "POST", "/account/link", token, { key });
    expect(linked.status).toBe(200);
    expect(await linked.json()).toMatchObject({ plan: { tier: "pro" }, key: { hint: key.slice(-4) } });
    await expectError(await handle(api("/v1/rates", trial), env, deps), 403, "disabled_key");
  });

  it("sends a past-due customer to billing instead of a second checkout", async () => {
    const { env, deps, as } = await accountSetup();
    const { key } = await provision(env, "pro");
    const token = await as("uid-1", "a@example.com");
    await call(env, deps, "POST", "/account/link", token, { key });
    await withSubscription({ id: "sub_1", status: "past_due", items: { data: [{ price: { id: "price_pro" } }] } }, async () => {
      expect((await call(env, deps, "PUT", "/account/ips", token, { ips: [] })).status).toBe(200);
    });
    await expectError(await checkout(env, deps, token), 409, "already_linked");
  });

  it("deletes a trial account, stops its key and keeps the trial used", async () => {
    const { env, deps, as } = await accountSetup();
    const token = await as();
    const key = await trialKey(env, deps, token);
    const gone = await call(env, deps, "DELETE", "/account", token);
    expect([gone.status, await gone.json()]).toEqual([200, { deleted: true }]);
    await expectError(await handle(api("/v1/rates", key), env, deps), 403, "disabled_key");
    expect(await (await call(env, deps, "GET", "/account", token)).json()).toMatchObject({ plan: null, key: null, ips: [] });
    await expectError(await call(env, deps, "POST", "/account/trial", await as("uid-new")), 409, "trial_used");
    expect((await call(env, deps, "DELETE", "/account", token)).status).toBe(200);
  });

  it("clears the usage counters on delete and frees the mailbox after a year", async () => {
    const { env, deps, as } = await accountSetup();
    const token = await as();
    const key = await trialKey(env, deps, token);
    const daily = env.DAILY as unknown as ReturnType<typeof fakeNamespace>;
    const claims = env.CLAIM as unknown as ReturnType<typeof fakeNamespace>;
    const counted = () => [...daily.stores.values()].filter((store) => store.size > 0).length;
    expect((await handle(api("/v1/rates", key), env, deps)).status).toBe(200);
    expect(counted()).toBe(1);
    const from = Date.now();
    expect((await call(env, deps, "DELETE", "/account", token)).status).toBe(200);
    const meter = [...daily.alarms.keys()][0];
    expect(Math.abs((daily.alarms.get(meter) ?? 0) - from - CLEAR_AFTER_MS)).toBeLessThan(60_000);
    await daily.objs.get(meter)?.alarm?.();
    expect(counted()).toBe(0);
    const mark = [...claims.alarms.keys()].find((name) => name.startsWith("trial-mail:")) ?? "";
    expect(Math.abs((claims.alarms.get(mark) ?? 0) - from - LOCK_TTL_MS)).toBeLessThan(60_000);
    await claims.objs.get(mark)?.alarm?.();
    expect((await call(env, deps, "POST", "/account/trial", await as("uid-new"))).status).toBe(201);
  });

  it("clears the counters of keys the account had before", async () => {
    const { env } = await accountSetup();
    const kept = new Map<string, unknown>();
    const storage = {
      get: async (name: string) => kept.get(name),
      put: async (name: string, value: unknown) => void kept.set(name, value),
      delete: async (name: string) => kept.delete(name),
    } as unknown as DurableObjectStorage;
    const { hash: first } = await provision(env, "pro");
    await accountOperation(env, storage, { op: "attach", hash: first });
    const stored = JSON.parse(env.KEYS.data.get(`key:${first}`) ?? "{}");
    await env.KEYS.put(`key:${first}`, JSON.stringify({ ...stored, status: "revoked" }));
    const { hash: second } = await provision(env, "starter");
    await accountOperation(env, storage, { op: "attach", hash: second });
    await accountOperation(env, storage, { op: "attach", hash: second });
    expect(await accountOperation(env, storage, { op: "close", hash: second, final: true })).toMatchObject({ ok: true });
    const daily = env.DAILY as unknown as ReturnType<typeof fakeNamespace>;
    expect([...daily.alarms.keys()].sort()).toEqual([first, second].sort());
    expect(kept.size).toBe(0);
  });

  it("deletes only after a recent sign-in", async () => {
    const { env, deps, as } = await accountSetup();
    const key = await trialKey(env, deps, await as());
    const old = await as("uid-1", "a@example.com", { auth_time: Math.floor(NOW / 1000) - 241 });
    await expectError(await call(env, deps, "DELETE", "/account", old), 403, "recent_sign_in_required");
    await expectError(await call(env, deps, "DELETE", "/account", await as("uid-1", "a@example.com", { auth_time: undefined })), 403, "recent_sign_in_required");
    expect((await handle(api("/v1/rates", key), env, deps)).status).toBe(200);
  });

  it("refuses to delete while the plan renews, and revokes the key for good once it is cancelled", async () => {
    const { env, deps, as } = await accountSetup();
    const { key, hash } = await provision(env, "pro");
    const token = await as();
    await call(env, deps, "POST", "/account/link", token, { key });
    await expectError(await call(env, deps, "DELETE", "/account", token), 409, "subscription_active");
    expect((await handle(api("/v1/rates", key), env, deps)).status).toBe(200);
    await withSubscription({ ...ACTIVE_SUB_1, cancel_at_period_end: true }, async () => {
      expect((await call(env, deps, "DELETE", "/account", token)).status).toBe(200);
    });
    await expectError(await handle(api("/v1/rates", key), env, deps), 403, "disabled_key");
    await callSync(env.CLAIM, "sub_1");
    const stored = JSON.parse(env.KEYS.data.get(`key:${hash}`) ?? "{}");
    expect([stored.status, stored.uid]).toEqual(["revoked", undefined]);
  });

  it("clears the personal fields when the subscription has already ended, also on replaced keys", async () => {
    const { env, deps, as } = await accountSetup();
    const { key, hash: first } = await provision(env, "pro");
    const token = await as();
    await call(env, deps, "POST", "/account/link", token, { key });
    await call(env, deps, "PUT", "/account/ips", token, { ips: ["203.0.113.0/24"] });
    const { key: second } = (await (await call(env, deps, "POST", "/account/key", token)).json()) as { key: string };
    await withSubscription({ ...ACTIVE_SUB_1, status: "canceled" }, async () => {
      await callSync(env.CLAIM, "sub_1");
      const ended = JSON.parse(env.KEYS.data.get(`key:${await sha256Hex(second)}`) ?? "{}");
      expect([ended.status, ended.ips, ended.uid]).toEqual(["revoked", [], undefined]);
      expect((await call(env, deps, "DELETE", "/account", token)).status).toBe(200);
    });
    for (const hash of [first, await sha256Hex(second)]) {
      const { status, ips, uid } = JSON.parse(env.KEYS.data.get(`key:${hash}`) ?? "{}");
      expect([status, ips, uid]).toEqual(["revoked", [], undefined]);
    }
  });

  it("still opens billing after the subscription has ended", async () => {
    const { env, deps, as } = await accountSetup();
    const { key } = await provision(env, "pro");
    const token = await as();
    await call(env, deps, "POST", "/account/link", token, { key });
    await withSubscription({ ...ACTIVE_SUB_1, status: "canceled" }, async () => {
      await callSync(env.CLAIM, "sub_1");
    });
    const res = await call(env, deps, "POST", "/account/billing", token);
    expect(res.status).toBe(200);
    expect(await res.json()).toEqual({ url: "https://billing.stripe.test/session" });
  });

  it("refuses to delete when the key was revoked by hand but the plan still renews", async () => {
    const { env, deps, as } = await accountSetup();
    const { key, hash } = await provision(env, "pro");
    const token = await as();
    await call(env, deps, "POST", "/account/link", token, { key });
    const stored = JSON.parse(env.KEYS.data.get(`key:${hash}`) ?? "{}");
    await env.KEYS.put(`key:${hash}`, JSON.stringify({ ...stored, status: "revoked" }));
    await expectError(await call(env, deps, "DELETE", "/account", token), 409, "subscription_active");
  });

  it("lets an unverified email delete its account, under the same rules", async () => {
    const { env, deps, as } = await accountSetup();
    const { key } = await provision(env, "pro");
    await call(env, deps, "POST", "/account/link", await as(), { key });
    const unverified = await as("uid-1", "a@example.com", { email_verified: false });
    await expectError(await call(env, deps, "DELETE", "/account", unverified), 409, "subscription_active");
    const other = await as("uid-2", "b@example.com", { email_verified: false });
    expect((await call(env, deps, "DELETE", "/account", other)).status).toBe(200);
  });

  it("keeps a linked key working when an unclaimed paid checkout blocks the delete", async () => {
    const { env, deps, as } = await accountSetup();
    const token = await as();
    const session = "/v1/checkout/sessions/cs_test_abcdefgh";
    expect((await checkout(env, deps, token)).status).toBe(200);
    const { key } = await provision(env, "pro");
    await call(env, deps, "POST", "/account/link", token, { key });
    stripeRoutes[session] = { status: "complete", subscription: { id: "sub_9", status: "active" } };
    await withSubscription({ ...ACTIVE_SUB_1, cancel_at_period_end: true }, async () => {
      await expectError(await call(env, deps, "DELETE", "/account", token), 409, "order_open");
      expect((await handle(api("/v1/rates", key), env, deps)).status).toBe(200);
    });
    delete stripeRoutes[session];
  });

  it("refuses to delete while a paid checkout has not been claimed", async () => {
    const { env, deps, as } = await accountSetup();
    const token = await as("uid-7", "g@example.com");
    const session = "/v1/checkout/sessions/cs_test_abcdefgh";
    const trial = await trialKey(env, deps, token);
    expect((await checkout(env, deps, token)).status).toBe(200);
    stripeRoutes[session] = { status: "complete", subscription: { id: "sub_9", status: "active" } };
    await expectError(await call(env, deps, "DELETE", "/account", token), 409, "order_open");
    expect((await handle(api("/v1/rates", trial), env, deps)).status).toBe(200);
    stripeRoutes[session] = { status: "complete", subscription: { id: "sub_9", status: "active", cancel_at_period_end: true } };
    expect((await call(env, deps, "DELETE", "/account", token)).status).toBe(200);
    delete stripeRoutes[session];
  });

  it("counts plus-addressed mail on any domain as one mailbox", async () => {
    const { env, deps, as } = await accountSetup();
    expect((await call(env, deps, "POST", "/account/trial", await as("uid-2", "me+1@outlook.com"))).status).toBe(201);
    await expectError(await call(env, deps, "POST", "/account/trial", await as("uid-3", "me+2@outlook.com")), 409, "trial_used");
  });

  it("leaves the account routes out of the published spec while accounts are off", async () => {
    const res = await handle(new Request("https://data.test/v1/openapi.json", { headers: { origin: ORIGIN } }), makeEnv(), makeDeps());
    const doc = (await res.json()) as { paths: Record<string, unknown> };
    expect(Object.keys(doc.paths).filter((path) => path.startsWith("/v1/account"))).toEqual([]);
  });
});

const SESSION = "/v1/checkout/sessions/cs_test_abcdefgh";

async function paidSession(overrides: Record<string, unknown> = {}) {
  return {
    status: "complete",
    payment_status: "paid",
    customer: "cus_2",
    subscription: { id: "sub_2", status: "active" },
    metadata: { claim_hash: await sha256Hex(NONCE), tier: "pro", uid: "uid-1" },
    ...overrides,
  };
}

async function abandonedCheckout(withTrial = true) {
  const setup = await accountSetup();
  const token = await setup.as();
  delete stripeRoutes[SESSION];
  const trial = withTrial ? await trialKey(setup.env, setup.deps, token) : "";
  expect((await checkout(setup.env, setup.deps, token)).status).toBe(200);
  stripeRoutes[SESSION] = await paidSession();
  return { ...setup, token, trial };
}

function claim(env: Env, deps: Deps) {
  return call(env, deps, "POST", "/checkout/claim", undefined, { session_id: "cs_test_abcdefgh", nonce: NONCE });
}

async function paidOrderOf(env: Env, deps: Deps, token: string) {
  const res = await call(env, deps, "GET", "/account", token);
  expect(res.status).toBe(200);
  return ((await res.json()) as { paidOrder: boolean }).paidOrder;
}

async function newKeyOf(res: Response) {
  expect(res.status).toBe(200);
  const body = (await res.json()) as { key: string };
  expect(Object.keys(body)).toEqual(["key"]);
  return body.key;
}

const dataStatus = async (env: Env, deps: Deps, key: string) => (await handle(api("/v1/rates", key), env, deps)).status;

function activeRecords(env: Env) {
  return [...env.KEYS.data.entries()]
    .filter(([name]) => name.startsWith("key:"))
    .map(([, value]) => JSON.parse(value) as { status: string; stripeSubscription: string })
    .filter((record) => record.stripeSubscription === "sub_2" && record.status === "active");
}

describe("paid order without a key", () => {
  afterEach(() => {
    delete stripeRoutes[SESSION];
  });

  it("issues the key from the dashboard, ends the trial key and refuses a late claim", async () => {
    const { env, deps, token, trial } = await abandonedCheckout();
    expect(await paidOrderOf(env, deps, token)).toBe(true);
    const key = await newKeyOf(await call(env, deps, "POST", "/account/key", token));
    expect(await dataStatus(env, deps, key)).toBe(200);
    expect(await dataStatus(env, deps, trial)).toBe(403);
    expect(await (await call(env, deps, "GET", "/account", token)).json()).toMatchObject({ plan: { tier: "pro", status: "active" }, paidOrder: false });
    await expectError(await claim(env, deps), 410, "already_claimed");
    expect(await dataStatus(env, deps, key)).toBe(200);
    expect(activeRecords(env)).toHaveLength(1);
  });

  it("works for a buyer without a trial", async () => {
    const { env, deps, token } = await abandonedCheckout(false);
    const key = await newKeyOf(await call(env, deps, "POST", "/account/key", token));
    expect(await dataStatus(env, deps, key)).toBe(200);
  });

  it("keeps one active key when the claim could not attach it", async () => {
    const { env, deps, token, trial } = await abandonedCheckout();
    failPutOnce(env.KEYS, `key:${await sha256Hex(trial)}`);
    expect((await claim(env, deps)).status).toBe(503);
    expect(await paidOrderOf(env, deps, token)).toBe(true);
    const key = await newKeyOf(await call(env, deps, "POST", "/account/key", token));
    expect(await dataStatus(env, deps, key)).toBe(200);
    expect(activeRecords(env)).toHaveLength(1);
    await expectError(await claim(env, deps), 410, "already_claimed");
  });

  it("refuses a late claim whose first attempt never stored its key", async () => {
    const { env, deps, token } = await abandonedCheckout();
    failPutOnce(env.KEYS, "key:");
    expect((await claim(env, deps)).status).toBe(503);
    const key = await newKeyOf(await call(env, deps, "POST", "/account/key", token));
    await expectError(await claim(env, deps), 410, "already_claimed");
    expect(await dataStatus(env, deps, key)).toBe(200);
  });

  it("leaves only one of two concurrent keys working", async () => {
    const { env, deps, token } = await abandonedCheckout();
    const both = await Promise.all([call(env, deps, "POST", "/account/key", token), call(env, deps, "POST", "/account/key", token)]);
    const keys = await Promise.all(both.map(newKeyOf));
    const statuses = await Promise.all(keys.map((key) => dataStatus(env, deps, key)));
    expect(statuses.filter((status) => status === 200)).toHaveLength(1);
    expect(activeRecords(env)).toHaveLength(1);
  });

  it("recovers a second purchase after a cancelled one", async () => {
    const { env, deps, as } = await accountSetup();
    const { key: first, hash } = await provision(env, "pro");
    const token = await as();
    await call(env, deps, "POST", "/account/link", token, { key: first });
    const stored = JSON.parse(env.KEYS.data.get(`key:${hash}`) ?? "{}");
    await env.KEYS.put(`key:${hash}`, JSON.stringify({ ...stored, status: "revoked" }));
    expect((await checkout(env, deps, token)).status).toBe(200);
    stripeRoutes[SESSION] = await paidSession();
    const key = await newKeyOf(await call(env, deps, "POST", "/account/key", token));
    expect(await dataStatus(env, deps, key)).toBe(200);
  });

  it.each([
    ["an open checkout", { status: "open", payment_status: "unpaid" }],
    ["an expired checkout", { status: "expired", payment_status: "unpaid" }],
    ["an unpaid checkout", { payment_status: "unpaid" }],
    ["a cancelled subscription", { subscription: { id: "sub_2", status: "canceled" } }],
    ["another account's checkout", { metadata: { tier: "pro", uid: "uid-2" } }],
  ])("keeps the present answers for %s", async (_name, overrides) => {
    const { env, deps, token, trial, as, calls } = await abandonedCheckout();
    stripeRoutes[SESSION] = await paidSession(overrides);
    expect(await paidOrderOf(env, deps, token)).toBe(false);
    const next = await newKeyOf(await call(env, deps, "POST", "/account/key", token));
    expect(await dataStatus(env, deps, next)).toBe(200);
    expect(await dataStatus(env, deps, trial)).toBe(403);
    expect(await (await call(env, deps, "GET", "/account", token)).json()).toMatchObject({ plan: { tier: "trial" } });
    expect(calls.filter((c) => c.url.endsWith("/expire"))).toHaveLength(0);
    await expectError(await call(env, deps, "POST", "/account/key", await as("uid-9", "z@example.com")), 409, "no_key");
  });

  it("answers no_key for an unpaid checkout without a trial", async () => {
    const { env, deps, token } = await abandonedCheckout(false);
    stripeRoutes[SESSION] = await paidSession({ status: "open", payment_status: "unpaid" });
    await expectError(await call(env, deps, "POST", "/account/key", token), 409, "no_key");
  });

  it("never replaces a key that belongs to nobody or was revoked", async () => {
    const { env, deps, token } = await abandonedCheckout(false);
    const hash = "a".repeat(64);
    const record = { plan: "pro", status: "active", stripeCustomer: "cus_2", stripeSubscription: "sub_2", created: 1 };
    await env.KEYS.put(`key:${hash}`, JSON.stringify(record));
    await env.KEYS.put("sub:sub_2", hash);
    expect(await paidOrderOf(env, deps, token)).toBe(false);
    await expectError(await call(env, deps, "POST", "/account/key", token), 409, "no_key");
    await env.KEYS.put(`key:${hash}`, JSON.stringify({ ...record, uid: "uid-1", status: "revoked" }));
    expect(await paidOrderOf(env, deps, token)).toBe(false);
    await expectError(await call(env, deps, "POST", "/account/key", token), 409, "no_key");
    expect(activeRecords(env)).toHaveLength(0);
  });

  it("changes nothing while Stripe is down", async () => {
    const { env, deps, token, trial } = await abandonedCheckout();
    stubFetch([feed(), (url) => (url.includes("/v1/checkout/sessions/") ? new Response("x", { status: 500 }) : null), stripe]);
    expect(await paidOrderOf(env, deps, token)).toBe(false);
    await expectError(await call(env, deps, "POST", "/account/key", token), 503, "data_unavailable");
    expect(await dataStatus(env, deps, trial)).toBe(200);
  });

  it("gives up on a hanging Stripe after about two seconds", async () => {
    const { env, deps, token } = await abandonedCheckout();
    const hang = (url: string, init?: RequestInit) =>
      url.includes("/v1/checkout/sessions/")
        ? new Promise<Response>((_resolve, reject) => init?.signal?.addEventListener("abort", () => reject(init.signal?.reason)))
        : null;
    stubFetch([feed(), hang, stripe]);
    const from = Date.now();
    expect(await paidOrderOf(env, deps, token)).toBe(false);
    expect(Date.now() - from).toBeLessThan(4000);
  });

  it("stops asking Stripe after too many account loads", async () => {
    const { env, deps, token, calls } = await abandonedCheckout();
    for (let i = 0; i < 30; i++) expect(await paidOrderOf(env, deps, token)).toBe(true);
    const asked = calls.filter((c) => c.url.includes("/v1/checkout/sessions/")).length;
    expect(await paidOrderOf(env, deps, token)).toBe(false);
    expect(calls.filter((c) => c.url.includes("/v1/checkout/sessions/"))).toHaveLength(asked);
  });

  it("does not bring back a deleted account", async () => {
    const { env, deps, token } = await abandonedCheckout(false);
    const route = "/v1/subscriptions/sub_2";
    const renewing = stripeRoutes[route];
    const ending = { id: "sub_2", status: "active", cancel_at_period_end: true };
    stripeRoutes[route] = ending;
    stripeRoutes[SESSION] = await paidSession({ subscription: ending });
    try {
      expect((await call(env, deps, "DELETE", "/account", token)).status).toBe(200);
      expect(await callRecover(env.CLAIM, "cs_test_abcdefgh", "uid-1")).toEqual({ ok: false, status: 409, error: "no_key" });
      expect(await (await call(env, deps, "GET", "/account", token)).json()).toMatchObject({ plan: null, key: null });
      expect(activeRecords(env)).toHaveLength(0);
    } finally {
      stripeRoutes[route] = renewing;
    }
  });

  it("closes an open checkout before linking an older key, and refuses a paid one", async () => {
    const { env, deps, token, calls } = await abandonedCheckout(false);
    const { key } = await provision(env, "pro");
    await expectError(await call(env, deps, "POST", "/account/link", token, { key }), 409, "already_linked");
    stripeRoutes[SESSION] = { status: "open" };
    stripeRoutes[`${SESSION}/expire`] = {};
    expect((await call(env, deps, "POST", "/account/link", token, { key })).status).toBe(200);
    expect(calls.filter((c) => c.url.endsWith(`${SESSION}/expire`))).toHaveLength(1);
    delete stripeRoutes[`${SESSION}/expire`];
  });

  it("ends a replaced paid key when the account is deleted", async () => {
    const { env, deps, as } = await accountSetup();
    const token = await as();
    const { key, hash } = await provision(env, "pro");
    await call(env, deps, "POST", "/account/link", token, { key });
    const newer = "b".repeat(64);
    const record = { plan: "pro", status: "active", stripeCustomer: "cus_2", stripeSubscription: "sub_2", created: 1, uid: "uid-1" };
    await env.KEYS.put(`key:${newer}`, JSON.stringify(record));
    await env.KEYS.put("sub:sub_2", newer);
    await callAccountOp(env.CLAIM, "uid-1", { op: "attach", hash: newer });
    const route = "/v1/subscriptions/sub_2";
    const renewing = stripeRoutes[route];
    stripeRoutes[route] = { id: "sub_2", status: "active", cancel_at_period_end: true };
    try {
      await expectError(await call(env, deps, "DELETE", "/account", token), 409, "subscription_active");
      await withSubscription({ ...ACTIVE_SUB_1, cancel_at_period_end: true }, async () => {
        expect((await call(env, deps, "DELETE", "/account", token)).status).toBe(200);
      });
    } finally {
      stripeRoutes[route] = renewing;
    }
    const stored = JSON.parse(env.KEYS.data.get(`key:${hash}`) ?? "{}");
    expect([stored.status, stored.uid]).toEqual(["revoked", undefined]);
    await expectError(await handle(api("/v1/rates", key), env, deps), 403, "disabled_key");
  });

  it("ends no key when the current plan still renews, then ends both", async () => {
    const { env, deps, as } = await accountSetup();
    const token = await as();
    const { key, hash } = await provision(env, "pro");
    await call(env, deps, "POST", "/account/link", token, { key });
    const newer = "b".repeat(64);
    const record = { plan: "pro", status: "active", stripeCustomer: "cus_2", stripeSubscription: "sub_2", created: 1, uid: "uid-1" };
    await env.KEYS.put(`key:${newer}`, JSON.stringify(record));
    await env.KEYS.put("sub:sub_2", newer);
    await callAccountOp(env.CLAIM, "uid-1", { op: "attach", hash: newer });
    await withSubscription({ ...ACTIVE_SUB_1, cancel_at_period_end: true }, async () => {
      await expectError(await call(env, deps, "DELETE", "/account", token), 409, "subscription_active");
      expect((await handle(api("/v1/rates", key), env, deps)).status).toBe(200);
      const route = "/v1/subscriptions/sub_2";
      const renewing = stripeRoutes[route];
      stripeRoutes[route] = { id: "sub_2", status: "active", cancel_at_period_end: true };
      try {
        expect((await call(env, deps, "DELETE", "/account", token)).status).toBe(200);
      } finally {
        stripeRoutes[route] = renewing;
      }
    });
    for (const name of [hash, newer]) expect(JSON.parse(env.KEYS.data.get(`key:${name}`) ?? "{}").status).toBe("revoked");
  });

  it("returns billing to the account page and shows no renewal date for a paused key", async () => {
    const { env, deps, as, calls } = await accountSetup();
    const { key } = await provision(env, "pro");
    const token = await as();
    await call(env, deps, "POST", "/account/link", token, { key });
    await call(env, deps, "POST", "/account/billing", token);
    const form = new URLSearchParams(String(calls.find((c) => c.url.endsWith("/v1/billing_portal/sessions"))?.init?.body));
    expect(form.get("return_url")).toBe(`${ORIGIN}/account`);
    await withSubscription({ ...ACTIVE_SUB_1, status: "past_due" }, async () => {
      await callSync(env.CLAIM, "sub_1");
    });
    expect(await (await call(env, deps, "GET", "/account", token)).json()).toMatchObject({ plan: { status: "past_due", renewsAt: null, endsAt: null } });
  });
});
