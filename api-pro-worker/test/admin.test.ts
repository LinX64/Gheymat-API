import { afterEach, describe, expect, it, vi } from "vitest";
import { callAccess } from "../src/access";
import { cancelByEmail, changeCustomer, giveByEmail, listCustomers } from "../src/admin";
import { AdminApi } from "../src/admin-entry";
import { callSync } from "../src/claim";
import { GoogleKeys } from "../src/firebase";
import { handle } from "../src/index";
import { api, feedFetch, LATEST, makeDeps, makeEnv, NOW, provision, stubFetch } from "./helpers";

afterEach(() => vi.unstubAllGlobals());

const PROJECT = "gheymat-6508d";
const ORIGIN = { origin: "https://gheymatapp.com" };
const LATER = Math.floor(NOW / 1000) + 86_400;
const b64 = (value: string | Uint8Array) => Buffer.from(value).toString("base64url");

async function setup() {
  const pair = (await crypto.subtle.generateKey({ name: "RSASSA-PKCS1-v1_5", modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: "SHA-256" }, true, ["sign", "verify"])) as CryptoKeyPair;
  const jwk = { ...((await crypto.subtle.exportKey("jwk", pair.publicKey)) as JsonWebKey), kid: "k1" };
  const env = makeEnv({ ACCOUNTS: "on", FIREBASE_PROJECT: PROJECT });
  const deps = { ...makeDeps(), keys: new GoogleKeys(async () => new Response(JSON.stringify({ keys: [jwk] }), { headers: { "cache-control": "max-age=3600" } })) };
  const subs = new Map<string, Record<string, unknown>>();
  const stripe = (url: string) => {
    const { hostname, pathname } = new URL(url);
    if (hostname !== "api.stripe.com") return null;
    if (pathname === "/v1/subscriptions") return Response.json({ has_more: false, data: [...subs.values()] });
    const one = subs.get(pathname.split("/").pop() ?? "");
    return one ? Response.json(one) : new Response("missing", { status: 404 });
  };
  stubFetch([feedFetch({ "v1/latest": { doc: LATEST } }), stripe]);
  const subscribe = (id: string, status = "active", uid?: string) =>
    subs.set(id, { id, status, created: 5, customer: { id: `cus_${id}`, email: `${id}@example.com` }, metadata: uid ? { uid } : {}, current_period_end: LATER, items: { data: [{ price: { id: "price_starter" } }] } });
  const token = async (uid: string, email: string) => {
    const s = Math.floor(deps.now() / 1000);
    const claims = { aud: PROJECT, iss: `https://securetoken.google.com/${PROJECT}`, sub: uid, email, email_verified: true, iat: s - 10, auth_time: s - 10, exp: s + 3000 };
    const body = `${b64(JSON.stringify({ alg: "RS256", kid: "k1" }))}.${b64(JSON.stringify(claims))}`;
    return `${body}.${b64(new Uint8Array(await crypto.subtle.sign("RSASSA-PKCS1-v1_5", pair.privateKey, new TextEncoder().encode(body))))}`;
  };
  const as = async (uid: string, path = "/v1/account", method = "GET", email = `${uid}@example.com`, body?: unknown) =>
    handle(api(path, await token(uid, email), { method, headers: ORIGIN, ...(body ? { body: JSON.stringify(body) } : {}) }), env, deps);
  const trial = async (uid: string, email?: string) => ((await (await as(uid, "/v1/account/trial", "POST", email)).json()) as { key: string }).key;
  const rates = (key: string) => handle(api("/v1/rates", key), env, deps);
  const change = (id: string, action: Parameters<typeof changeCustomer>[3]) => changeCustomer(env, deps.now(), id, action);
  const view = async (uid: string) => (await (await as(uid)).json()) as any;
  return { env, deps, subs, subscribe, as, trial, rates, change, view };
}

describe("free access", () => {
  it("lifts a trial to a daily plan and ends by itself", async () => {
    const { deps, trial, rates, change, view } = await setup();
    const key = await trial("u1");
    for (let i = 0; i < 5; i++) expect((await rates(key)).status).toBe(200);
    expect((await rates(key)).status).toBe(402);
    expect(await change("u1", { type: "free", plan: "pro", until: LATER })).toEqual({ ok: true });
    const res = await rates(key);
    expect([res.status, res.headers.get("x-ratelimit-limit")]).toEqual([200, "10000"]);
    expect((await view("u1")).plan).toEqual({ tier: "pro", status: "active", renewsAt: null, endsAt: new Date(LATER * 1000).toISOString() });
    deps.clock.t = LATER * 1000 + 1;
    expect((await rates(key)).status).toBe(402);
    expect((await view("u1")).plan.tier).toBe("trial");
  });
  it("ends when the owner ends it", async () => {
    const { trial, rates, change } = await setup();
    const key = await trial("u1");
    await change("u1", { type: "free", plan: "business", until: null });
    expect((await rates(key)).headers.get("x-ratelimit-limit")).toBe("100000");
    await change("u1", { type: "endFree" });
    expect((await rates(key)).headers.get("x-ratelimit-limit")).toBe("5");
  });
  it("waits for an email that has no account and is used once", async () => {
    const { env, trial, rates, view } = await setup();
    expect(await giveByEmail(env, NOW, "New.Friend@gmail.com", "pro", null)).toEqual({ ok: true });
    expect((await listCustomers(env, NOW)).customers).toMatchObject([{ status: "waiting", email: "New.Friend@gmail.com", plan: "pro" }]);
    const key = await trial("u9", "newfriend@gmail.com");
    expect((await rates(key)).headers.get("x-ratelimit-limit")).toBe("10000");
    expect([...env.KEYS.data.keys()].filter((name) => name.startsWith("grant:"))).toEqual([]);
    expect((await view("u9")).plan.tier).toBe("pro");
  });
  it("can be taken back before the person signs up", async () => {
    const { env } = await setup();
    await giveByEmail(env, NOW, "a@example.com", "pro", null);
    expect(await cancelByEmail(env, "a@example.com")).toEqual({ ok: true });
    expect((await listCustomers(env, NOW)).customers).toEqual([]);
  });
  it("lets a customer whose plan ended make a new key, also after a used trial", async () => {
    const { env, subs, subscribe, trial, rates, change, view } = await setup();
    await trial("u1");
    subscribe("sub_1", "active", "u1");
    const { hash } = await provision(env);
    await env.KEYS.put(`key:${hash}`, JSON.stringify({ plan: "starter", status: "active", stripeCustomer: "cus_1", stripeSubscription: "sub_1", created: 1, uid: "u1" }));
    const { callAccountOp } = await import("../src/claim");
    await callAccountOp(env.CLAIM, "u1", { op: "attach", hash });
    subs.get("sub_1")!.status = "canceled";
    await callSync(env.CLAIM, "sub_1");
    expect((await view("u1")).trial.available).toBe(false);
    await change("u1", { type: "free", plan: "pro", until: null });
    expect(await view("u1")).toMatchObject({ plan: null, trial: { available: true } });
    const key = await trial("u1");
    expect((await rates(key)).headers.get("x-ratelimit-limit")).toBe("10000");
  });
  it("survives a payment update, keeps a late customer working and never lowers a paid plan", async () => {
    const { env, subs, subscribe, rates, change } = await setup();
    subscribe("sub_1");
    const { key } = await provision(env);
    await change("sub_1", { type: "free", plan: "pro", until: null });
    subs.get("sub_1")!.status = "past_due";
    await callSync(env.CLAIM, "sub_1");
    expect((await rates(key)).headers.get("x-ratelimit-limit")).toBe("10000");
    await change("sub_1", { type: "endFree" });
    expect((await rates(key)).status).toBe(403);
    subs.get("sub_1")!.status = "active";
    await callSync(env.CLAIM, "sub_1");
    expect((await rates(key)).headers.get("x-ratelimit-limit")).toBe("3");
  });
});

describe("other changes", () => {
  it("blocks through a payment update, a new key, a checkout and account deletion", async () => {
    const { env, trial, rates, change, as, view } = await setup();
    const key = await trial("u1");
    await change("u1", { type: "free", plan: "pro", until: null });
    await change("u1", { type: "block" });
    expect((await rates(key)).status).toBe(403);
    expect((await view("u1")).plan.status).toBe("blocked");
    const fresh = ((await (await as("u1", "/v1/account/key", "POST")).json()) as { key: string }).key;
    expect((await rates(fresh)).status).toBe(403);
    const checkout = await as("u1", "/v1/checkout", "POST", undefined, { email: "u1@example.com", tier: "pro", nonce: "A".repeat(43) });
    expect(checkout.status).toBe(403);
    await change("u1", { type: "delete" });
    expect(await callAccess(env, "u1")).toEqual({ blocked: true });
    expect((await as("u1", "/v1/account/trial", "POST")).status).toBe(403);
    await change("u1", { type: "unblock" });
    expect(env.KEYS.data.has("access:u1")).toBe(false);
  });
  it("sets and resets a limit and refuses bad ones", async () => {
    const { trial, rates, change } = await setup();
    const key = await trial("u1");
    for (const limit of [0, 1.5, 1_000_001]) expect(await change("u1", { type: "limit", limit })).toMatchObject({ status: 400 });
    await change("u1", { type: "limit", limit: 7 });
    expect((await rates(key)).headers.get("x-ratelimit-limit")).toBe("7");
    await change("u1", { type: "limit", limit: null });
    expect((await rates(key)).headers.get("x-ratelimit-limit")).toBe("5");
  });
  it("keeps every one of several changes made at once", async () => {
    const { env, trial, change } = await setup();
    await trial("u1");
    await Promise.all([change("u1", { type: "block" }), change("u1", { type: "limit", limit: 9 }), change("u1", { type: "free", plan: "pro", until: null })]);
    expect(await callAccess(env, "u1")).toEqual({ blocked: true, limit: 9, grant: { plan: "pro", until: null } });
  });
  it("replaces a key without showing it, edits addresses and deletes", async () => {
    const { env, trial, rates, change, view } = await setup();
    const key = await trial("u1");
    expect(await change("u1", { type: "replaceKey" })).toEqual({ ok: true });
    expect((await rates(key)).status).toBe(403);
    expect(await change("u1", { type: "ips", ips: ["203.0.113.9"] })).toEqual({ ok: true });
    expect(await change("u1", { type: "ips", ips: ["nope"] })).toMatchObject({ status: 400 });
    expect((await view("u1")).ips).toEqual(["203.0.113.9"]);
    expect(await change("u1", { type: "delete" })).toEqual({ ok: true });
    expect((await listCustomers(env, NOW)).customers).toEqual([]);
  });
  it("refuses what it cannot do", async () => {
    const { env, subscribe, change } = await setup();
    subscribe("sub_1");
    await provision(env);
    expect(await change("sub_1", { type: "replaceKey" })).toMatchObject({ error: "not_linked" });
    expect(await change("sub_1", { type: "delete" })).toMatchObject({ error: "not_linked" });
    expect(await change("u5", { type: "replaceKey" })).toMatchObject({ error: "no_key" });
    expect(await change("../x", { type: "block" })).toMatchObject({ status: 400 });
    expect(await change("u5", { type: "nope" } as never)).toMatchObject({ status: 400 });
    expect(await change("u5", { type: "free", plan: "trial", until: null })).toMatchObject({ status: 400 });
    expect(await change("u5", { type: "free", plan: "pro", until: 5 })).toMatchObject({ status: 400 });
    expect(await giveByEmail(env, NOW, "nope", "pro", null)).toMatchObject({ status: 400 });
    expect(await cancelByEmail(env, "nope")).toMatchObject({ status: 400 });
  });
});

describe("customer list", () => {
  it("shows paid, late, ended, uncollected and trial customers once each, without a full key or hash", async () => {
    const { env, subscribe, trial, rates } = await setup();
    const key = await trial("u1");
    await rates(key);
    subscribe("sub_1", "past_due");
    const paid = await provision(env, "starter", "disabled");
    subscribe("sub_2", "active", "u2");
    subscribe("sub_3", "canceled");
    const list = await new AdminApi(undefined as never, env).list();
    const by = Object.fromEntries(list.customers.map((one) => [one.id, one]));
    expect(Object.keys(by).sort()).toEqual(["sub_1", "u1", "u2"]);
    expect(by.sub_1).toMatchObject({ status: "late", email: "sub_1@example.com", plan: "starter", uid: null });
    expect(by.u2).toMatchObject({ status: "nokey", email: "sub_2@example.com" });
    expect(by.u1).toMatchObject({ status: "active", plan: "trial", lifetime: true, limit: 5, usage: { today: 1 } });
    const sent = JSON.stringify(list);
    for (const secret of [key, paid.key, paid.hash]) expect(sent).not.toContain(secret);
  });
  it("is not reachable over the web", async () => {
    const { env, deps } = await setup();
    for (const path of ["/v1/admin", "/v1/admin/list", "/admin"]) expect((await handle(api(path), env, deps)).status).toBeGreaterThanOrEqual(400);
  });
  it("passes changes through the entry", async () => {
    const { env } = await setup();
    const entry = new AdminApi(undefined as never, env);
    expect(await entry.change("u1", { type: "block" })).toEqual({ ok: true });
    expect(await entry.giveByEmail("a@example.com", "pro", null)).toEqual({ ok: true });
    expect(await entry.cancelByEmail("a@example.com")).toEqual({ ok: true });
  });
});
