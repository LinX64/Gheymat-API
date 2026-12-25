import { sha256 } from "@noble/hashes/sha2.js";
import { bytesToHex } from "@noble/hashes/utils.js";
import { afterEach, describe, expect, it, vi } from "vitest";
import { handle } from "../src/index";
import { callRegister } from "../src/claim";
import { sha256Hex } from "../src/keys";
import { type FakeKV, NOW, api, makeDeps, makeEnv, provision, stripeSignature, stubFetch } from "./helpers";

afterEach(() => vi.unstubAllGlobals());

const ORIGIN = "https://gheymatapp.com";
const T = Math.floor(NOW / 1000);
const NONCE = "N".repeat(43);
const hexOf = (value: string) => bytesToHex(sha256(new TextEncoder().encode(value)));
const OTHER_NONCE = "M".repeat(43);

async function claimEnv(nonce = NONCE) {
  const env = makeEnv();
  await callRegister(env.CLAIM, "cs_test_abc12345", hexOf(nonce));
  return env;
}

function subscriptionFetch(sub: { status?: string; price?: string; httpStatus?: number }) {
  return stubFetch([
    (url) => {
      if (!url.startsWith("https://api.stripe.com/v1/subscriptions/")) return null;
      if (sub.httpStatus) return new Response("{}", { status: sub.httpStatus });
      return Response.json({ id: "sub_1", status: sub.status, items: { data: [{ price: { id: sub.price ?? "price_pro" } }] } });
    },
  ]);
}

const post = (path: string, body: string, headers: Record<string, string> = {}) =>
  new Request(`https://data.test${path}`, { method: "POST", body, headers });

function webhook(env: ReturnType<typeof makeEnv>, event: unknown, t = T, secret = "whsec_fake") {
  const body = JSON.stringify(event);
  return handle(post("/v1/stripe/webhook", body, { "stripe-signature": stripeSignature(body, secret, t) }), env, makeDeps());
}

describe("webhook", () => {
  const event = (id: string, type: string, object: Record<string, unknown>) => ({ id, type, data: { object } });

  it("rejects a bad signature, a missing header and a stale timestamp", async () => {
    const env = makeEnv();
    const e = event("evt_1", "invoice.payment_failed", {});
    expect((await webhook(env, e, T, "whsec_other")).status).toBe(400);
    expect((await handle(post("/v1/stripe/webhook", JSON.stringify(e)), env, makeDeps())).status).toBe(400);
    expect((await webhook(env, e, T - 301)).status).toBe(400);
    expect((await webhook(env, e, T + 301)).status).toBe(400);
    expect((await webhook(env, e, T - 299)).status).toBe(200);
  });
  it("verifies the raw body, not a re-serialisation", async () => {
    const env = makeEnv();
    const raw = '{"id": "evt_raw",  "type":"invoice.payment_failed","data":{"object":{}}}';
    const ok = await handle(post("/v1/stripe/webhook", raw, { "stripe-signature": stripeSignature(raw, "whsec_fake", T) }), env, makeDeps());
    expect(ok.status).toBe(200);
    const tampered = await handle(post("/v1/stripe/webhook", raw.replace("  ", " "), { "stripe-signature": stripeSignature(raw, "whsec_fake", T) }), env, makeDeps());
    expect(tampered.status).toBe(400);
  });
  it("accepts any of several v1 signatures", async () => {
    const env = makeEnv();
    const body = JSON.stringify(event("evt_m", "invoice.payment_failed", {}));
    const good = stripeSignature(body, "whsec_fake", T);
    const header = `t=${T},v1=${"0".repeat(64)},${good.split(",")[1]}`;
    expect((await handle(post("/v1/stripe/webhook", body, { "stripe-signature": header }), env, makeDeps())).status).toBe(200);
  });
  it("sets the key status from the subscription fetched from Stripe", async () => {
    const expected: Record<string, string> = { canceled: "revoked", incomplete_expired: "revoked", unpaid: "disabled", past_due: "disabled", incomplete: "disabled", paused: "disabled" };
    for (const [status, stored] of Object.entries(expected)) {
      const env = makeEnv();
      const { key, hash } = await provision(env, "pro");
      subscriptionFetch({ status });
      const res = await webhook(env, event(`evt_${status}`, "customer.subscription.updated", { id: "sub_1", status: "active" }));
      expect(res.status).toBe(200);
      expect(JSON.parse(env.KEYS.data.get(`key:${hash}`)!).status).toBe(stored);
      const denied = await handle(api("/v1/rates", key), env, makeDeps());
      expect([denied.status, await denied.json()]).toEqual([403, { error: "disabled_key" }]);
    }
  });
  it("ignores the status in the event body and the event order", async () => {
    const env = makeEnv();
    const { hash } = await provision(env, "pro");
    const status = () => JSON.parse(env.KEYS.data.get(`key:${hash}`)!).status;
    subscriptionFetch({ status: "past_due" });
    await webhook(env, event("evt_1", "customer.subscription.updated", { id: "sub_1", status: "active" }));
    expect(status()).toBe("disabled");
    subscriptionFetch({ status: "active" });
    await webhook(env, event("evt_2", "customer.subscription.updated", { id: "sub_1", status: "past_due" }));
    expect(status()).toBe("active");
    await webhook(env, event("evt_3", "customer.subscription.updated", { id: "sub_1", status: "canceled" }));
    expect(status()).toBe("active");
  });
  it("restores trialing and active, and keeps a canceled subscription permanently revoked with no expiry", async () => {
    const env = makeEnv();
    const { hash } = await provision(env, "pro", "disabled");
    const status = () => JSON.parse(env.KEYS.data.get(`key:${hash}`)!).status;
    subscriptionFetch({ status: "trialing" });
    await webhook(env, event("evt_t", "customer.subscription.updated", { id: "sub_1" }));
    expect(status()).toBe("active");
    subscriptionFetch({ status: "canceled" });
    await webhook(env, event("evt_c", "customer.subscription.deleted", { id: "sub_1" }));
    expect(status()).toBe("revoked");
    subscriptionFetch({ status: "active" });
    await webhook(env, event("evt_a", "customer.subscription.updated", { id: "sub_1" }));
    expect(status()).toBe("revoked");
    expect([...env.KEYS.data.keys()].filter((k) => k.startsWith("subts:"))).toEqual([]);
    expect(env.KEYS.ttl.get("evt:evt_c")).toBeDefined();
    expect(env.KEYS.ttl.get(`key:${hash}`)).toBeUndefined();
  });
  it("treats a subscription Stripe no longer knows as canceled", async () => {
    const env = makeEnv();
    const { hash } = await provision(env, "pro");
    subscriptionFetch({ httpStatus: 404 });
    expect((await webhook(env, event("evt_n", "customer.subscription.deleted", { id: "sub_1" }))).status).toBe(200);
    expect(JSON.parse(env.KEYS.data.get(`key:${hash}`)!).status).toBe("revoked");
  });
  it("answers 500 and records nothing when Stripe cannot be reached, so the event is retried", async () => {
    const env = makeEnv();
    const { hash } = await provision(env, "pro");
    subscriptionFetch({ httpStatus: 500 });
    const e = event("evt_x", "customer.subscription.updated", { id: "sub_1" });
    expect((await webhook(env, e)).status).toBe(500);
    expect(env.KEYS.data.has("evt:evt_x")).toBe(false);
    subscriptionFetch({ status: "past_due" });
    expect((await webhook(env, e)).status).toBe(200);
    expect(JSON.parse(env.KEYS.data.get(`key:${hash}`)!).status).toBe("disabled");
  });
  it("reconciles the plan from the subscription price and keeps the plan for an unknown price", async () => {
    const env = makeEnv();
    const { hash } = await provision(env, "starter");
    const plan = () => JSON.parse(env.KEYS.data.get(`key:${hash}`)!).plan;
    subscriptionFetch({ status: "active", price: "price_pro" });
    await webhook(env, event("evt_p1", "customer.subscription.updated", { id: "sub_1" }));
    expect(plan()).toBe("pro");
    subscriptionFetch({ status: "active", price: "price_starter" });
    await webhook(env, event("evt_p2", "customer.subscription.updated", { id: "sub_1" }));
    expect(plan()).toBe("starter");
    subscriptionFetch({ status: "active", price: "price_hand_issued" });
    await webhook(env, event("evt_p3", "customer.subscription.updated", { id: "sub_1" }));
    expect(plan()).toBe("starter");
  });
  it("keeps a plan the owner set by hand when the price is not listed", async () => {
    const env = makeEnv();
    const { hash } = await provision(env, "pro");
    subscriptionFetch({ status: "active", price: "price_pro" });
    await webhook(env, event("evt_h1", "customer.subscription.updated", { id: "sub_1" }));
    const stored = JSON.parse(env.KEYS.data.get(`key:${hash}`)!);
    await env.KEYS.put(`key:${hash}`, JSON.stringify({ ...stored, plan: "business", stripeCustomer: "cus_moved" }));
    subscriptionFetch({ status: "active", price: "price_hand_issued" });
    await webhook(env, event("evt_h2", "customer.subscription.updated", { id: "sub_1" }));
    expect(JSON.parse(env.KEYS.data.get(`key:${hash}`)!)).toMatchObject({ plan: "business", stripeCustomer: "cus_moved", status: "active" });
  });
  it("re-fetches on a payment failure and disables a key whose subscription is past due", async () => {
    const env = makeEnv();
    const { hash } = await provision(env, "pro");
    subscriptionFetch({ status: "past_due" });
    const log = vi.spyOn(console, "log").mockImplementation(() => undefined);
    await webhook(env, event("evt_pf", "invoice.payment_failed", { id: "in_1", subscription: "sub_1" }));
    log.mockRestore();
    expect(JSON.parse(env.KEYS.data.get(`key:${hash}`)!).status).toBe("disabled");
  });
  it("reads the subscription from the nested invoice parent", async () => {
    const env = makeEnv();
    const { hash } = await provision(env, "pro");
    subscriptionFetch({ status: "past_due" });
    const log = vi.spyOn(console, "log").mockImplementation(() => undefined);
    await webhook(env, event("evt_pn", "invoice.payment_failed", { id: "in_1", parent: { subscription_details: { subscription: "sub_1" } } }));
    log.mockRestore();
    expect(JSON.parse(env.KEYS.data.get(`key:${hash}`)!).status).toBe("disabled");
  });
  it("keeps a revoked key revoked when the subscription is active", async () => {
    const env = makeEnv();
    const { hash } = await provision(env, "pro", "revoked");
    subscriptionFetch({ status: "active" });
    await webhook(env, event("evt_rv", "customer.subscription.updated", { id: "sub_1" }));
    expect(JSON.parse(env.KEYS.data.get(`key:${hash}`)!).status).toBe("revoked");
  });
  it("ignores subscriptions it has no key for", async () => {
    const env = makeEnv();
    subscriptionFetch({ status: "canceled" });
    expect((await webhook(env, event("evt_z", "customer.subscription.deleted", { id: "sub_unknown" }))).status).toBe(200);
  });
  it("sends the Stripe secret only to the configured API base", async () => {
    const env = makeEnv();
    await provision(env, "pro");
    const calls = subscriptionFetch({ status: "active" });
    await webhook(env, event("evt_h", "customer.subscription.updated", { id: "sub_1" }));
    expect(calls[0].url).toBe("https://api.stripe.com/v1/subscriptions/sub_1");
  });
  it("rejects every event when the webhook secret is empty", async () => {
    const env = makeEnv({ STRIPE_WEBHOOK_SECRET: "" });
    expect((await webhook(env, event("evt_e", "invoice.payment_failed", {}), T, "")).status).toBe(400);
  });
  it("ignores a completed session event and logs payment failures without key action", async () => {
    const env = makeEnv();
    const { hash } = await provision(env, "pro");
    await webhook(env, event("evt_s", "checkout.session.completed", { id: "cs_test_1", subscription: "sub_9", customer: "cus_9", metadata: { tier: "pro" } }));
    expect(env.KEYS.data.get("session:cs_test_1")).toBeUndefined();
    const log = vi.spyOn(console, "log").mockImplementation(() => undefined);
    await webhook(env, event("evt_f", "invoice.payment_failed", { id: "in_1" }));
    expect(log).toHaveBeenCalledTimes(1);
    expect(JSON.stringify(log.mock.calls)).not.toContain("whsec_fake");
    log.mockRestore();
    expect(JSON.parse(env.KEYS.data.get(`key:${hash}`)!).status).toBe("active");
  });
});

describe("checkout", () => {
  const body = { email: "a@b.co", tier: "pro", useCase: "dashboards", nonce: NONCE };
  const req = (b: unknown, headers: Record<string, string> = { origin: ORIGIN }) =>
    post("/v1/checkout", typeof b === "string" ? b : JSON.stringify(b), { "content-type": "application/json", ...headers });
  const stripe = () =>
    stubFetch([(url) => (url.startsWith("https://api.stripe.com/v1/checkout/sessions") ? Response.json({ id: "cs_test_abc12345", url: "https://checkout.stripe.test/c/1" }) : null)]);

  it("creates a subscription session with the tier price", async () => {
    const calls = stripe();
    const res = await handle(req(body), makeEnv(), makeDeps());
    expect([res.status, await res.json()]).toEqual([200, { url: "https://checkout.stripe.test/c/1" }]);
    expect(res.headers.get("access-control-allow-origin")).toBe(ORIGIN);
    const form = new URLSearchParams(calls[0].init!.body as string);
    expect(form.get("mode")).toBe("subscription");
    expect(form.get("line_items[0][price]")).toBe("price_pro");
    expect(form.get("customer_email")).toBe("a@b.co");
    expect(form.get("success_url")).toBe("https://gheymatapp.com/api/success?session_id={CHECKOUT_SESSION_ID}");
    expect(form.get("metadata[tier]")).toBe("pro");
    expect(form.get("metadata[claim_hash]")).toBe(await sha256Hex(NONCE));
    expect(form.toString()).not.toContain(NONCE);
    expect((calls[0].init!.headers as Record<string, string>).authorization).toBe("Bearer sk_test_fake");
  });
  it("does not sell the business tier online", async () => {
    const calls = stripe();
    const res = await handle(req({ ...body, tier: "business" }), makeEnv(), makeDeps());
    expect([res.status, await res.json()]).toEqual([400, { error: "bad_request" }]);
    expect(calls).toHaveLength(0);
  });
  it("checks the origin", async () => {
    stripe();
    for (const headers of [{} as Record<string, string>, { origin: "https://evil.example" }, { origin: "https://gheymatapp.com.evil.example" }]) {
      const res = await handle(req(body, headers), makeEnv(), makeDeps());
      expect([res.status, await res.json()]).toEqual([403, { error: "forbidden_origin" }]);
    }
    const www = await handle(req(body, { origin: "https://www.gheymatapp.com" }), makeEnv(), makeDeps());
    expect(www.status).toBe(200);
    const pre = await handle(new Request("https://data.test/v1/checkout", { method: "OPTIONS", headers: { origin: ORIGIN } }), makeEnv(), makeDeps());
    expect(pre.status).toBe(204);
  });
  it("validates the input", async () => {
    stripe();
    const bad = [
      "{", "[]", { ...body, tier: "gold" }, { ...body, email: "nope" }, { ...body, email: `${"a".repeat(250)}@b.co` },
      { ...body, useCase: "x".repeat(501) }, { ...body, useCase: 5 },
      { ...body, nonce: undefined }, { ...body, nonce: "short" }, { ...body, nonce: "!".repeat(43) }, { ...body, nonce: 5 },
    ];
    for (const b of bad) expect((await handle(req(b), makeEnv(), makeDeps())).status).toBe(400);
  });
  it("caps the body size", async () => {
    stripe();
    const res = await handle(req({ ...body, useCase: "x".repeat(5000) }), makeEnv(), makeDeps());
    expect(res.status).toBe(413);
  });
  it("limits requests per IP", async () => {
    stripe();
    const env = makeEnv();
    const statuses: number[] = [];
    for (let i = 0; i < 11; i++) {
      statuses.push((await handle(req(body, { origin: ORIGIN, "cf-connecting-ip": "1.2.3.4" }), env, makeDeps())).status);
    }
    expect(statuses.at(-1)).toBe(429);
    expect(statuses.slice(0, 10).every((s) => s === 200)).toBe(true);
  });
  it("limits requests per IPv6 /64, not per address", async () => {
    stripe();
    const env = makeEnv();
    const statuses: number[] = [];
    for (let i = 0; i < 11; i++) {
      const ip = `2001:db8:1:2:${i.toString(16)}:aaaa::${i + 1}`;
      statuses.push((await handle(req(body, { origin: ORIGIN, "cf-connecting-ip": ip }), env, makeDeps())).status);
    }
    expect(statuses.at(-1)).toBe(429);
    const other = await handle(req(body, { origin: ORIGIN, "cf-connecting-ip": "2001:db8:1:3::1" }), env, makeDeps());
    expect(other.status).toBe(200);
  });
  it("has no global cap: many different clients all get through", async () => {
    stripe();
    const env = makeEnv();
    for (let i = 0; i < 70; i++) {
      const res = await handle(req(body, { origin: ORIGIN, "cf-connecting-ip": `10.0.${Math.floor(i / 200)}.${i}` }), env, makeDeps());
      expect(res.status).toBe(200);
    }
  });
  it("registers the claim hash under the Stripe session id", async () => {
    stripe();
    const env = makeEnv();
    await handle(req(body), env, makeDeps());
    const ns = env.CLAIM as unknown as { stores: Map<string, Map<string, unknown>>; alarms: Map<string, number> };
    expect(ns.stores.get("cs_test_abc12345")!.get("registered")).toBe(await sha256Hex(NONCE));
    expect(ns.alarms.get("cs_test_abc12345")).toBeGreaterThan(Date.now() + 47 * 3600 * 1000);
  });
  it("503 when Stripe returns no session id", async () => {
    stubFetch([() => Response.json({ url: "https://checkout.stripe.test/c/1" })]);
    expect((await handle(req(body), makeEnv(), makeDeps())).status).toBe(503);
  });
  it("503 when the price is not configured or Stripe fails", async () => {
    stripe();
    expect((await handle(req(body), makeEnv({ PRICE_PRO: "" }), makeDeps())).status).toBe(503);
    stubFetch([() => new Response("x", { status: 500 })]);
    expect((await handle(req(body), makeEnv(), makeDeps())).status).toBe(503);
  });
});

describe("claim", () => {
  const SESSION = "cs_test_abc12345";
  const paid = (over: Record<string, unknown> = {}, sub: Record<string, unknown> = {}, claimHash = hashOf(NONCE)) => ({
    status: "complete",
    payment_status: "paid",
    customer: "cus_1",
    metadata: { tier: "business", claim_hash: claimHash },
    subscription: { id: "sub_77", status: "active", ...sub },
    ...over,
  });
  function hashOf(value: string): string {
    return hexOf(value);
  }
  const claimReq = (payload: unknown = { session_id: SESSION, nonce: NONCE }, headers: Record<string, string> = { origin: ORIGIN }) =>
    new Request("https://data.test/v1/checkout/claim", {
      method: "POST",
      body: typeof payload === "string" ? payload : JSON.stringify(payload),
      headers: { "content-type": "application/json", ...headers },
    });
  const stripeSession = (session: unknown, delay = 0, subscription: { status?: string } = { status: "active" }) => {
    const calls = stubFetch([
      async (url) => {
        if (url.startsWith("https://api.stripe.com/v1/subscriptions/")) return Response.json({ id: "sub_77", ...subscription });
        if (!url.startsWith("https://api.stripe.com/v1/checkout/sessions/")) return null;
        if (delay) await new Promise((r) => setTimeout(r, delay));
        return Response.json(session);
      },
    ]);
    return calls;
  };

  it("mints one key, stores only its hash, and the key works", async () => {
    stripeSession(paid());
    const env = await claimEnv();
    const res = await handle(claimReq(), env, makeDeps());
    const { key, plan } = (await res.json()) as { key: string; plan: string };
    expect(res.status).toBe(200);
    expect(plan).toBe("business");
    expect(key).toMatch(/^gdk_[A-Za-z0-9_-]{43}$/);
    expect([...env.KEYS.data.keys(), ...env.KEYS.data.values()].some((s) => s.includes(key))).toBe(false);
    stubFetch([() => new Response("x", { status: 500 })]);
    const data = await handle(api("/v1/rates", key), env, makeDeps());
    expect(data.status).toBe(503);
    expect(data.headers.get("x-ratelimit-limit")).toBe("100000");
  });
  it("answers a retry with the same nonce with the same key and issues one key record", async () => {
    stripeSession(paid());
    const env = await claimEnv();
    const first = (await (await handle(claimReq(), env, makeDeps())).json()) as { key: string };
    const second = await handle(claimReq(), env, makeDeps());
    expect([second.status, ((await second.json()) as { key: string }).key]).toEqual([200, first.key]);
    expect([...env.KEYS.data.keys()].filter((k) => k.startsWith("key:")).length).toBe(1);
  });
  it("refuses a wrong nonce with 403 forbidden, before and after the key is issued", async () => {
    stripeSession(paid());
    const env = await claimEnv();
    const before = await handle(claimReq({ session_id: SESSION, nonce: OTHER_NONCE }), env, makeDeps());
    expect([before.status, await before.json()]).toEqual([403, { error: "forbidden" }]);
    expect((await handle(claimReq(), env, makeDeps())).status).toBe(200);
    const after = await handle(claimReq({ session_id: SESSION, nonce: OTHER_NONCE }), env, makeDeps());
    expect([after.status, await after.json()]).toEqual([403, { error: "forbidden" }]);
  });
  it("refuses a session created without a matching claim hash", async () => {
    stripeSession(paid({ metadata: { tier: "pro" } }));
    const res = await handle(claimReq(), await claimEnv(), makeDeps());
    expect([res.status, await res.json()]).toEqual([403, { error: "forbidden" }]);
  });
  it("rejects an unregistered session id and a wrong nonce locally, with no Stripe call", async () => {
    const calls = stripeSession(paid());
    const unknown = await handle(claimReq(), makeEnv(), makeDeps());
    expect([unknown.status, await unknown.json()]).toEqual([403, { error: "forbidden" }]);
    const wrong = await handle(claimReq({ session_id: SESSION, nonce: OTHER_NONCE }), await claimEnv(), makeDeps());
    expect([wrong.status, await wrong.json()]).toEqual([403, { error: "forbidden" }]);
    expect(calls.length).toBe(0);
  });
  it("keeps the issued key encrypted at rest and returns it on retry", async () => {
    stripeSession(paid());
    const env = await claimEnv();
    const first = (await (await handle(claimReq(), env, makeDeps())).json()) as { key: string };
    const ns = env.CLAIM as unknown as { stores: Map<string, Map<string, unknown>> };
    const stored = ns.stores.get(SESSION)!;
    expect(JSON.stringify([...stored.entries()])).not.toContain(first.key);
    expect(JSON.stringify([...stored.entries()])).not.toContain(NONCE);
    const retry = (await (await handle(claimReq(), env, makeDeps())).json()) as { key: string };
    expect(retry.key).toBe(first.key);
  });
  it("drops the registration with the alarm", async () => {
    const env = await claimEnv();
    const ns = env.CLAIM as unknown as { objs: Map<string, { alarm(): Promise<void> }>; stores: Map<string, Map<string, unknown>> };
    await ns.objs.get(SESSION)!.alarm();
    expect(ns.stores.get(SESSION)!.has("registered")).toBe(false);
    const calls = stripeSession(paid());
    expect((await handle(claimReq(), env, makeDeps())).status).toBe(403);
    expect(calls.length).toBe(0);
  });
  it("validates the body: session id, nonce and method", async () => {
    stripeSession(paid());
    const env = await claimEnv();
    for (const payload of ["{", "[]", {}, { session_id: "bad id", nonce: NONCE }]) {
      expect((await handle(claimReq(payload), env, makeDeps())).status).toBe(400);
    }
    for (const payload of [{ session_id: SESSION }, { session_id: SESSION, nonce: "short" }, { session_id: SESSION, nonce: 5 }]) {
      const res = await handle(claimReq(payload), env, makeDeps());
      expect([res.status, await res.json()]).toEqual([403, { error: "forbidden" }]);
    }
    const get = await handle(new Request(`https://data.test/v1/checkout/claim?session_id=${SESSION}`, { headers: { origin: ORIGIN } }), env, makeDeps());
    expect([get.status, await get.json()]).toEqual([405, { error: "method_not_allowed" }]);
    expect((await handle(claimReq("x".repeat(3000)), env, makeDeps())).status).toBe(413);
  });
  it("two parallel claims with the same nonce get the same key", async () => {
    const calls = stripeSession(paid(), 10);
    const env = await claimEnv();
    const results = await Promise.all([handle(claimReq(), env, makeDeps()), handle(claimReq(), env, makeDeps())]);
    const keys = await Promise.all(results.map(async (r) => ((await r.json()) as { key: string }).key));
    expect(results.map((r) => r.status)).toEqual([200, 200]);
    expect(keys[0]).toBe(keys[1]);
    expect([...env.KEYS.data.keys()].filter((k) => k.startsWith("key:")).length).toBe(1);
    expect(calls.filter((c) => c.url.includes("/checkout/sessions/")).length).toBe(1);
  });
  it("forgets the pending key after 24 hours and then answers 410", async () => {
    stripeSession(paid());
    const env = await claimEnv();
    const before = Date.now();
    expect((await handle(claimReq(), env, makeDeps())).status).toBe(200);
    const ns = env.CLAIM as unknown as { alarms: Map<string, number>; objs: Map<string, { alarm(): Promise<void> }>; stores: Map<string, Map<string, unknown>> };
    const [id, at] = [...ns.alarms.entries()][0];
    expect(at - before).toBeGreaterThanOrEqual(24 * 3600 * 1000 - 1000);
    expect(at - before).toBeLessThanOrEqual(24 * 3600 * 1000 + 5000);
    await ns.objs.get(id)!.alarm();
    expect([...ns.stores.get(id)!.keys()]).not.toContain("pending");
    const res = await handle(claimReq(), env, makeDeps());
    expect([res.status, await res.json()]).toEqual([410, { error: "already_claimed" }]);
  });
  it("stores the key disabled when the subscription is canceled between payment and claim", async () => {
    stripeSession(paid(), 0, { status: "canceled" });
    const env = await claimEnv();
    const res = await handle(claimReq(), env, makeDeps());
    const { key } = (await res.json()) as { key: string };
    expect(res.status).toBe(200);
    const denied = await handle(api("/v1/rates", key), env, makeDeps());
    expect([denied.status, await denied.json()]).toEqual([403, { error: "disabled_key" }]);
  });
  it("answers 503 when the subscription cannot be re-checked and re-checks on the retry", async () => {
    stubFetch([
      (url) => (url.startsWith("https://api.stripe.com/v1/subscriptions/") ? new Response("{}", { status: 500 }) : null),
      (url) => (url.startsWith("https://api.stripe.com/v1/checkout/sessions/") ? Response.json(paid()) : null),
    ]);
    const env = await claimEnv();
    expect((await handle(claimReq(), env, makeDeps())).status).toBe(503);
    stripeSession(paid(), 0, { status: "canceled" });
    const retry = await handle(claimReq(), env, makeDeps());
    const { key } = (await retry.json()) as { key: string };
    expect(retry.status).toBe(200);
    expect((await handle(api("/v1/rates", key), env, makeDeps())).status).toBe(403);
  });
  it("revokes the key a subscription had before, so only the new key works", async () => {
    const env = await claimEnv();
    const old = await provision(env, "pro");
    stripeSession(paid({}, { id: "sub_1" }));
    const res = await handle(claimReq(), env, makeDeps());
    expect(res.status).toBe(200);
    expect(JSON.parse(env.KEYS.data.get(`key:${old.hash}`)!).status).toBe("revoked");
    expect(env.KEYS.data.get("sub:sub_1")).not.toBe(old.hash);
  });
  it("refuses before payment and does not burn the session", async () => {
    stripeSession(paid({ payment_status: "unpaid" }));
    const env = await claimEnv();
    const res = await handle(claimReq(), env, makeDeps());
    expect([res.status, await res.json()]).toEqual([402, { error: "payment_required" }]);
    stripeSession(paid({ status: "open" }));
    expect((await handle(claimReq(), env, makeDeps())).status).toBe(402);
    stripeSession(paid());
    expect((await handle(claimReq(), env, makeDeps())).status).toBe(200);
  });
  it("refuses a canceled subscription and an unknown tier", async () => {
    stripeSession(paid({}, { status: "canceled" }));
    const res = await handle(claimReq(), await claimEnv(), makeDeps());
    expect([res.status, await res.json()]).toEqual([409, { error: "not_active" }]);
    stripeSession(paid({ metadata: { tier: "gold", claim_hash: hashOf(NONCE) } }));
    expect((await handle(claimReq(), await claimEnv(), makeDeps())).status).toBe(503);
  });
  it("maps Stripe 404 and failures", async () => {
    stubFetch([() => new Response("{}", { status: 404 })]);
    expect((await handle(claimReq(), await claimEnv(), makeDeps())).status).toBe(404);
    stubFetch([() => new Response("{}", { status: 500 })]);
    expect((await handle(claimReq(), await claimEnv(), makeDeps())).status).toBe(503);
  });
  it("checks the origin", async () => {
    stripeSession(paid());
    const env = await claimEnv();
    expect((await handle(claimReq(undefined, {}), env, makeDeps())).status).toBe(403);
    expect((await handle(claimReq(undefined, { origin: "https://evil.example" }), env, makeDeps())).status).toBe(403);
  });
  it("has its own per-IP bucket of 60 per 10 minutes, apart from checkout", async () => {
    stripeSession(paid({ payment_status: "unpaid" }));
    const env = await claimEnv();
    const statuses: number[] = [];
    for (let i = 0; i < 61; i++) statuses.push((await handle(claimReq(undefined, { origin: ORIGIN, "cf-connecting-ip": "5.6.7.8" }), env, makeDeps())).status);
    expect(statuses.slice(0, 60).every((x) => x === 402)).toBe(true);
    expect(statuses[60]).toBe(429);
  });
});

describe("error contract for the checkout page", () => {
  const body = JSON.stringify({ email: "a@b.co", tier: "pro", nonce: NONCE });
  const SESSION = "cs_test_abc12345";
  const checkout = (init: { method?: string; body?: string; headers?: Record<string, string> } = {}) =>
    new Request("https://data.test/v1/checkout", {
      method: init.method ?? "POST",
      body: init.method === "GET" ? undefined : (init.body ?? body),
      headers: { origin: ORIGIN, ...init.headers },
    });
  const claim = (headers: Record<string, string> = { origin: ORIGIN }, id = SESSION, nonce = NONCE) =>
    new Request("https://data.test/v1/checkout/claim", { method: "POST", body: JSON.stringify({ session_id: id, nonce }), headers });
  const session = (over: Record<string, unknown> = {}, sub: Record<string, unknown> = {}) => () =>
    stubFetch([
      () =>
        Response.json({
          status: "complete",
          payment_status: "paid",
          customer: "cus_1",
          metadata: { tier: "pro", claim_hash: hexOf(NONCE) },
          subscription: { id: "sub_1", status: "active", ...sub },
          ...over,
        }),
    ]);
  const stripeDown = () => stubFetch([() => new Response("{}", { status: 500 })]);

  const table: { route: string; status: number; error: string; run: () => Promise<Response> }[] = [
    { route: "checkout", status: 400, error: "bad_request", run: () => handle(checkout({ body: "{" }), makeEnv(), makeDeps()) },
    { route: "checkout", status: 400, error: "bad_request", run: () => handle(checkout({ body: JSON.stringify({ email: "nope", tier: "pro", nonce: NONCE }) }), makeEnv(), makeDeps()) },
    { route: "checkout", status: 403, error: "forbidden_origin", run: () => handle(checkout({ headers: { origin: "https://evil.example" } }), makeEnv(), makeDeps()) },
    { route: "checkout", status: 405, error: "method_not_allowed", run: () => handle(checkout({ method: "GET" }), makeEnv(), makeDeps()) },
    { route: "checkout", status: 413, error: "payload_too_large", run: () => handle(checkout({ body: "x".repeat(5000) }), makeEnv(), makeDeps()) },
    {
      route: "checkout",
      status: 429,
      error: "too_many_requests",
      run: async () => {
        const env = await claimEnv();
        let last = new Response();
        for (let i = 0; i < 11; i++) last = await handle(checkout(), env, makeDeps());
        return last;
      },
    },
    { route: "checkout", status: 503, error: "data_unavailable", run: async () => {
      stripeDown();
      return handle(checkout(), makeEnv(), makeDeps());
    } },
    { route: "claim", status: 400, error: "bad_request", run: async () => handle(claim({ origin: ORIGIN }, "bad id"), await claimEnv(), makeDeps()) },
    { route: "claim", status: 402, error: "payment_required", run: async () => {
      session({ payment_status: "unpaid" })();
      return handle(claim(), await claimEnv(), makeDeps());
    } },
    { route: "claim", status: 403, error: "forbidden_origin", run: async () => handle(claim({}), await claimEnv(), makeDeps()) },
    { route: "claim", status: 404, error: "unknown_session", run: async () => {
      stubFetch([() => new Response("{}", { status: 404 })]);
      return handle(claim(), await claimEnv(), makeDeps());
    } },
    { route: "claim", status: 405, error: "method_not_allowed", run: async () => handle(new Request("https://data.test/v1/checkout/claim", { method: "GET", headers: { origin: ORIGIN } }), await claimEnv(), makeDeps()) },
    { route: "claim", status: 403, error: "forbidden", run: async () => {
      session()();
      return handle(claim({ origin: ORIGIN }, SESSION, OTHER_NONCE), await claimEnv(), makeDeps());
    } },
    { route: "claim", status: 409, error: "not_active", run: async () => {
      session({}, { status: "canceled" })();
      return handle(claim(), await claimEnv(), makeDeps());
    } },
    {
      route: "claim",
      status: 410,
      error: "already_claimed",
      run: async () => {
        const env = await claimEnv();
        session()();
        await handle(claim(), env, makeDeps());
        const ns = env.CLAIM as unknown as { objs: Map<string, { alarm(): Promise<void> }> };
        for (const o of ns.objs.values()) await o.alarm();
        return handle(claim(), env, makeDeps());
      },
    },
    {
      route: "claim",
      status: 429,
      error: "too_many_requests",
      run: async () => {
        const env = await claimEnv();
        let last = new Response();
        for (let i = 0; i < 61; i++) last = await handle(claim(), env, makeDeps());
        return last;
      },
    },
    { route: "claim", status: 503, error: "data_unavailable", run: async () => {
      stripeDown();
      return handle(claim(), await claimEnv(), makeDeps());
    } },
  ];

  it.each(table.map((row) => [`${row.route} ${row.status} ${row.error}`, row] as const))("%s", async (_name, row) => {
    const res = await row.run();
    expect([res.status, await res.json()]).toEqual([row.status, { error: row.error }]);
  });

  it("pins the full code list the site handles", () => {
    expect([...new Set(table.map((row) => row.error))].sort()).toEqual([
      "already_claimed",
      "bad_request",
      "data_unavailable",
      "forbidden",
      "forbidden_origin",
      "method_not_allowed",
      "not_active",
      "payload_too_large",
      "payment_required",
      "too_many_requests",
      "unknown_session",
    ]);
  });
});

describe("stripe api base", () => {
  it("always uses the production host", async () => {
    const calls = stubFetch([() => Response.json({ id: "cs_test_abc12345", url: "https://checkout.stripe.test/c/1" })]);
    const res = await handle(
      new Request("https://data.test/v1/checkout", {
        method: "POST",
        body: JSON.stringify({ email: "a@b.co", tier: "starter", nonce: NONCE }),
        headers: { origin: ORIGIN },
      }),
      makeEnv(),
      makeDeps(),
    );
    expect(res.status).toBe(200);
    expect(calls[0].url).toBe("https://api.stripe.com/v1/checkout/sessions");
  });
});

describe("subscription updates", () => {
  const SESSION = "cs_test_abc12345";
  const event = (id: string) => ({ id, type: "customer.subscription.updated", data: { object: { id: "sub_1" } } });
  const remote = (status: string, price = "price_pro") => Response.json({ id: "sub_1", status, items: { data: [{ price: { id: price } }] } });
  const checkoutSession = (tier: string) =>
    Response.json({
      status: "complete",
      payment_status: "paid",
      customer: "cus_1",
      metadata: { tier, claim_hash: hexOf(NONCE) },
      subscription: { id: "sub_1", status: "active" },
    });

  function stripe(state: { status?: string; price?: string; tier?: string; httpStatus?: number }) {
    stubFetch([
      (url) => {
        if (url.includes("/v1/checkout/sessions/")) return checkoutSession(state.tier ?? "pro");
        if (!url.includes("/v1/subscriptions/")) return null;
        if (state.httpStatus) return new Response("{}", { status: state.httpStatus });
        return remote(state.status ?? "active", state.price);
      },
    ]);
  }

  function holdFirstRead(first: () => Response, later: () => Response, tier = "pro") {
    let release = () => {};
    let started = () => {};
    const gate = new Promise<void>((resolve) => (release = resolve));
    const reading = new Promise<void>((resolve) => (started = resolve));
    let reads = 0;
    stubFetch([
      async (url) => {
        if (url.includes("/v1/checkout/sessions/")) return checkoutSession(tier);
        if (!url.includes("/v1/subscriptions/")) return null;
        if (++reads > 1) return later();
        started();
        await gate;
        return first();
      },
    ]);
    return { reading, release: () => release() };
  }

  const claim = (env: ReturnType<typeof makeEnv>) =>
    handle(post("/v1/checkout/claim", JSON.stringify({ session_id: SESSION, nonce: NONCE }), { origin: ORIGIN }), env, makeDeps());
  const issued = async (env: ReturnType<typeof makeEnv>) => {
    const res = await claim(env);
    expect(res.status).toBe(200);
    const body = (await res.json()) as { key: string; plan: string };
    return { ...body, hash: await sha256Hex(body.key) };
  };
  const kvOf = (env: ReturnType<typeof makeEnv>) => env.KEYS as unknown as FakeKV;
  const record = (env: ReturnType<typeof makeEnv>, hash: string) =>
    JSON.parse(kvOf(env).data.get(`key:${hash}`)!) as { status: string; plan: string };
  const settle = () => new Promise((resolve) => setTimeout(resolve, 10));

  function staleRead(kv: FakeKV, target: string, value: string | null) {
    const get = kv.get.bind(kv);
    vi.spyOn(kv, "get").mockImplementation(async (key, options) => {
      if (key !== target) return get(key, options);
      if (value === null) return null;
      return options?.type === "json" ? JSON.parse(value) : value;
    });
  }

  function failPutOnce(kv: FakeKV, prefix: string) {
    const put = kv.put.bind(kv);
    let failed = false;
    vi.spyOn(kv, "put").mockImplementation(async (key, value, options) => {
      if (!failed && key.startsWith(prefix)) {
        failed = true;
        throw new Error("kv");
      }
      return put(key, value, options);
    });
  }

  it.each(["sub", "key"])("applies a cancel while the %s entry still reads empty", async (entry) => {
    const env = await claimEnv();
    stripe({});
    const { hash } = await issued(env);
    staleRead(kvOf(env), entry === "sub" ? "sub:sub_1" : `key:${hash}`, null);
    stripe({ status: "canceled" });
    expect((await webhook(env, event("evt_cancel"))).status).toBe(200);
    expect(record(env, hash).status).toBe("revoked");
  });

  it("applies overlapping events in turn", async () => {
    const env = makeEnv();
    const { hash } = await provision(env, "pro", "disabled");
    const held = holdFirstRead(() => remote("active"), () => remote("canceled"));
    const first = webhook(env, event("evt_first"));
    await held.reading;
    const second = webhook(env, event("evt_second"));
    await settle();
    held.release();
    expect((await Promise.all([first, second])).map((r) => r.status)).toEqual([200, 200]);
    expect(record(env, hash).status).toBe("revoked");
  });

  it("applies overlapping plan changes in turn", async () => {
    const env = makeEnv();
    const { hash } = await provision(env, "pro", "disabled");
    const held = holdFirstRead(() => remote("active", "price_pro"), () => remote("active", "price_starter"));
    const first = webhook(env, event("evt_first"));
    await held.reading;
    const second = webhook(env, event("evt_second"));
    await settle();
    held.release();
    await Promise.all([first, second]);
    expect(record(env, hash).plan).toBe("starter");
  });

  it("stays revoked when the store returns an earlier record", async () => {
    const env = makeEnv();
    const { hash } = await provision(env, "pro");
    const earlier = kvOf(env).data.get(`key:${hash}`)!;
    stripe({ status: "canceled" });
    await webhook(env, event("evt_cancel"));
    staleRead(kvOf(env), `key:${hash}`, earlier);
    stripe({ status: "active" });
    await webhook(env, event("evt_later"));
    expect(record(env, hash).status).toBe("revoked");
  });

  it("writes a change back even when the store returns an earlier matching record", async () => {
    const env = makeEnv();
    const { hash } = await provision(env, "pro");
    stripe({ status: "active" });
    await webhook(env, event("evt_start"));
    const earlier = kvOf(env).data.get(`key:${hash}`)!;
    stripe({ status: "past_due" });
    await webhook(env, event("evt_due"));
    staleRead(kvOf(env), `key:${hash}`, earlier);
    stripe({ status: "active" });
    await webhook(env, event("evt_paid"));
    expect(record(env, hash).status).toBe("active");
  });

  it("applies a cancel that arrives during a claim", async () => {
    const env = await claimEnv();
    const held = holdFirstRead(() => remote("active"), () => remote("canceled"));
    const claiming = claim(env);
    await held.reading;
    const hook = webhook(env, event("evt_cancel"));
    await settle();
    held.release();
    const res = await claiming;
    expect((await hook).status).toBe(200);
    const { key } = (await res.json()) as { key: string };
    expect(record(env, await sha256Hex(key)).status).toBe("revoked");
  });

  it.each([
    ["pro", "price_starter", "starter", "3"],
    ["starter", "price_pro", "pro", "10000"],
    ["business", "price_hand_issued", "business", "100000"],
  ])("claims a %s checkout on %s as %s", async (tier, price, plan, limit) => {
    const env = await claimEnv();
    stripe({ tier, price });
    const first = await issued(env);
    expect(first.plan).toBe(plan);
    expect(record(env, first.hash).plan).toBe(plan);
    expect(await (await claim(env)).json()).toEqual({ key: first.key, plan });
    stubFetch([() => new Response("x", { status: 500 })]);
    const res = await handle(api("/v1/rates", first.key), env, makeDeps());
    expect(res.headers.get("x-ratelimit-limit")).toBe(limit);
  });

  it("takes the current plan when a claim is retried", async () => {
    const env = await claimEnv();
    stripe({ httpStatus: 503 });
    expect((await claim(env)).status).toBe(503);
    stripe({ price: "price_starter" });
    expect((await issued(env)).plan).toBe("starter");
  });

  it("retries an event whose store write failed", async () => {
    const env = makeEnv();
    const { hash } = await provision(env, "pro");
    stripe({ status: "past_due" });
    failPutOnce(kvOf(env), "key:");
    const log = vi.spyOn(console, "log").mockImplementation(() => undefined);
    expect((await webhook(env, event("evt_w"))).status).toBe(500);
    expect(log.mock.calls).toEqual([["webhook_failed Error"]]);
    log.mockRestore();
    expect(kvOf(env).data.has("evt:evt_w")).toBe(false);
    expect((await webhook(env, event("evt_w"))).status).toBe(200);
    expect(record(env, hash).status).toBe("disabled");
  });

  it("retries a claim whose store write failed and keeps one key record", async () => {
    const env = await claimEnv();
    stripe({});
    failPutOnce(kvOf(env), "sub:");
    expect((await claim(env)).status).toBe(503);
    const { hash } = await issued(env);
    expect(kvOf(env).data.get("sub:sub_1")).toBe(hash);
    expect([...kvOf(env).data.keys()].filter((k) => k.startsWith("key:"))).toEqual([`key:${hash}`]);
  });

  it("updates a reissued key rather than the one it replaced", async () => {
    const env = await claimEnv();
    stripe({});
    const old = await issued(env);
    const next = await provision(env, "pro");
    stripe({ status: "past_due" });
    await webhook(env, event("evt_due"));
    expect(record(env, next.hash).status).toBe("disabled");
    expect(record(env, old.hash).status).toBe("active");
  });

  it("writes the key record once per claim", async () => {
    const env = await claimEnv();
    stripe({ price: "price_starter" });
    const put = vi.spyOn(kvOf(env), "put");
    await issued(env);
    expect(put.mock.calls.filter(([key]) => key.startsWith("key:"))).toHaveLength(1);
  });
});
