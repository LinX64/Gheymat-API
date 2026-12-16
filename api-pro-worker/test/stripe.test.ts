import { afterEach, describe, expect, it, vi } from "vitest";
import { handle } from "../src/index";
import { NOW, api, makeDeps, makeEnv, provision, stripeSignature, stubFetch } from "./helpers";

afterEach(() => vi.unstubAllGlobals());

const ORIGIN = "https://gheymatapp.com";
const T = Math.floor(NOW / 1000);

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
  it("disables the key on canceled, unpaid and past_due and ignores a replay", async () => {
    for (const status of ["canceled", "unpaid", "past_due"]) {
      const env = makeEnv();
      const { key } = await provision(env, "pro");
      const res = await webhook(env, event(`evt_${status}`, "customer.subscription.updated", { id: "sub_1", status }));
      expect(res.status).toBe(200);
      const denied = await handle(api("/v1/rates", key), env, makeDeps());
      expect([denied.status, await denied.json()]).toEqual([403, { error: "disabled_key" }]);
    }
    const env = makeEnv();
    await provision(env, "pro");
    const del = event("evt_del", "customer.subscription.deleted", { id: "sub_1" });
    expect(((await (await webhook(env, del)).json()) as { result: string }).result).toBe("handled");
    expect(((await (await webhook(env, del)).json()) as { result: string }).result).toBe("duplicate");
  });
  it("keeps a revoked key revoked and active subscriptions active", async () => {
    const env = makeEnv();
    const { hash } = await provision(env, "pro", "revoked");
    await webhook(env, event("evt_a", "customer.subscription.updated", { id: "sub_1", status: "canceled" }));
    expect(JSON.parse(env.KEYS.data.get(`key:${hash}`)!).status).toBe("revoked");
    const env2 = makeEnv();
    const p = await provision(env2, "pro");
    await webhook(env2, event("evt_b", "customer.subscription.updated", { id: "sub_1", status: "active" }));
    expect(JSON.parse(env2.KEYS.data.get(`key:${p.hash}`)!).status).toBe("active");
  });
  it("records a completed session as pending and logs payment failures without key action", async () => {
    const env = makeEnv();
    const { hash } = await provision(env, "pro");
    await webhook(env, event("evt_s", "checkout.session.completed", { id: "cs_test_1", subscription: "sub_9", customer: "cus_9", metadata: { tier: "pro" } }));
    expect(JSON.parse(env.KEYS.data.get("session:cs_test_1")!)).toEqual({ subscription: "sub_9", customer: "cus_9", tier: "pro", status: "pending" });
    const log = vi.spyOn(console, "log").mockImplementation(() => undefined);
    await webhook(env, event("evt_f", "invoice.payment_failed", { id: "in_1" }));
    expect(log).toHaveBeenCalledTimes(1);
    expect(JSON.stringify(log.mock.calls)).not.toContain("whsec_fake");
    log.mockRestore();
    expect(JSON.parse(env.KEYS.data.get(`key:${hash}`)!).status).toBe("active");
  });
});

describe("checkout", () => {
  const body = { email: "a@b.co", tier: "pro", useCase: "dashboards" };
  const req = (b: unknown, headers: Record<string, string> = { origin: ORIGIN }) =>
    post("/v1/checkout", typeof b === "string" ? b : JSON.stringify(b), { "content-type": "application/json", ...headers });
  const stripe = () =>
    stubFetch([(url) => (url.startsWith("https://api.stripe.com/v1/checkout/sessions") ? Response.json({ url: "https://checkout.stripe.test/c/1" }) : null)]);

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
    expect((calls[0].init!.headers as Record<string, string>).authorization).toBe("Bearer sk_test_fake");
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
      "{", "[]", { ...body, tier: "gold" }, { ...body, email: "nope" }, { ...body, email: "a".repeat(250) + "@b.co" },
      { ...body, useCase: "x".repeat(501) }, { ...body, useCase: 5 },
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
  it("503 when the price is not configured or Stripe fails", async () => {
    stripe();
    expect((await handle(req(body), makeEnv({ PRICE_PRO: "" }), makeDeps())).status).toBe(503);
    stubFetch([() => new Response("x", { status: 500 })]);
    expect((await handle(req(body), makeEnv(), makeDeps())).status).toBe(503);
  });
});

describe("claim", () => {
  const SESSION = "cs_test_abc12345";
  const paid = (over: Record<string, unknown> = {}, sub: Record<string, unknown> = {}) => ({
    status: "complete",
    payment_status: "paid",
    customer: "cus_1",
    metadata: { tier: "business" },
    subscription: { id: "sub_77", status: "active", ...sub },
    ...over,
  });
  const claimReq = (headers: Record<string, string> = { origin: ORIGIN }, id = SESSION) =>
    new Request(`https://data.test/v1/checkout/claim?session_id=${id}`, { headers });
  const stripeSession = (session: unknown, delay = 0) => {
    const calls = stubFetch([
      async (url) => {
        if (!url.startsWith("https://api.stripe.com/v1/checkout/sessions/")) return null;
        if (delay) await new Promise((r) => setTimeout(r, delay));
        return Response.json(session);
      },
    ]);
    return calls;
  };

  it("mints one key, stores only its hash, and the key works", async () => {
    stripeSession(paid());
    const env = makeEnv();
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
  it("two parallel claims give one key and one 410", async () => {
    const calls = stripeSession(paid(), 10);
    const env = makeEnv();
    const results = await Promise.all([handle(claimReq(), env, makeDeps()), handle(claimReq(), env, makeDeps())]);
    expect(results.map((r) => r.status).sort()).toEqual([200, 410]);
    const loser = results.find((r) => r.status === 410)!;
    expect(await loser.json()).toEqual({ error: "already_claimed" });
    expect([...env.KEYS.data.keys()].filter((k) => k.startsWith("key:")).length).toBe(1);
    expect(calls.length).toBe(1);
  });
  it("a second claim after success is 410", async () => {
    stripeSession(paid());
    const env = makeEnv();
    expect((await handle(claimReq(), env, makeDeps())).status).toBe(200);
    expect((await handle(claimReq(), env, makeDeps())).status).toBe(410);
  });
  it("refuses before payment and does not burn the session", async () => {
    stripeSession(paid({ payment_status: "unpaid" }));
    const env = makeEnv();
    const res = await handle(claimReq(), env, makeDeps());
    expect([res.status, await res.json()]).toEqual([402, { error: "payment_required" }]);
    stripeSession(paid({ status: "open" }));
    expect((await handle(claimReq(), env, makeDeps())).status).toBe(402);
    stripeSession(paid());
    expect((await handle(claimReq(), env, makeDeps())).status).toBe(200);
  });
  it("refuses a canceled subscription and an unknown tier", async () => {
    stripeSession(paid({}, { status: "canceled" }));
    const res = await handle(claimReq(), makeEnv(), makeDeps());
    expect([res.status, await res.json()]).toEqual([409, { error: "not_active" }]);
    stripeSession(paid({ metadata: { tier: "gold" } }));
    expect((await handle(claimReq(), makeEnv(), makeDeps())).status).toBe(503);
  });
  it("maps Stripe 404 and failures", async () => {
    stubFetch([() => new Response("{}", { status: 404 })]);
    expect((await handle(claimReq(), makeEnv(), makeDeps())).status).toBe(404);
    stubFetch([() => new Response("{}", { status: 500 })]);
    expect((await handle(claimReq(), makeEnv(), makeDeps())).status).toBe(503);
  });
  it("checks the origin and the session id", async () => {
    stripeSession(paid());
    const env = makeEnv();
    expect((await handle(claimReq({}), env, makeDeps())).status).toBe(403);
    expect((await handle(claimReq({ origin: "https://evil.example" }), env, makeDeps())).status).toBe(403);
    expect((await handle(claimReq({ origin: ORIGIN }, "bad id"), env, makeDeps())).status).toBe(400);
  });
});
