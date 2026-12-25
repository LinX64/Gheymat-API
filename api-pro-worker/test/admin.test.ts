import { afterEach, describe, expect, it, vi } from "vitest";
import { accessFor, callAccess, pickGrant } from "../src/access";
import { cancelByEmail, changeCustomer, giveByEmail, listCustomers } from "../src/admin";
import { AdminApi } from "../src/admin-entry";
import { callAccountOp, callKeyOp, callSync } from "../src/claim";
import { GoogleKeys } from "../src/firebase";
import { handle } from "../src/index";
import { api, failPutOnce, feedFetch, LATEST, makeDeps, makeEnv, NOW, provision, stubFetch } from "./helpers";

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
  it("goes to one account when two sign in at once", async () => {
    const { env } = await setup();
    await giveByEmail(env, NOW, "a@example.com", "pro", null);
    const both = await Promise.all([accessFor(env, "u1", "a+1@example.com", NOW), accessFor(env, "u2", "a+2@example.com", NOW)]);
    expect(both.filter((one) => one.grant)).toHaveLength(1);
  });
  it("does not come back from an old copy of the index after it ended", async () => {
    const { env, change } = await setup();
    await giveByEmail(env, NOW, "a@example.com", "pro", null);
    const [[name, value]] = [...env.KEYS.data].filter(([key]) => key.startsWith("grant:"));
    await accessFor(env, "u1", "a@example.com", NOW);
    await change("u1", { type: "endFree" });
    await env.KEYS.put(name, value);
    expect(await accessFor(env, "u1", "a@example.com", NOW)).toEqual({});
    expect(env.KEYS.data.has(name)).toBe(false);
  });
  it("reaches the same account again when the first try failed half way", async () => {
    const { env } = await setup();
    await giveByEmail(env, NOW, "a@example.com", "pro", null);
    const put = vi.spyOn(env.KEYS, "put").mockRejectedValue(new Error("kv"));
    await expect(accessFor(env, "u1", "a@example.com", NOW)).rejects.toThrow();
    put.mockRestore();
    expect(await accessFor(env, "u2", "a+2@example.com", NOW)).toEqual({});
    expect(await accessFor(env, "u1", "a@example.com", NOW)).toEqual({ grant: { plan: "pro", until: null } });
  });
  it("keeps better or later free access and drops an expired offer", async () => {
    const { env, change } = await setup();
    const pro = { plan: "pro", until: LATER } as const;
    const forever = { plan: "starter", until: null } as const;
    expect(pickGrant({ grant: pro }, forever, NOW)).toEqual(pro);
    expect(pickGrant({ grant: forever }, pro, NOW)).toEqual(forever);
    expect(pickGrant({ grant: pro }, { plan: "business", until: null }, NOW)).toEqual({ plan: "business", until: null });
    expect(pickGrant({ grant: pro }, forever, LATER * 1000 + 1)).toEqual(forever);
    await change("u1", { type: "free", ...forever });
    await giveByEmail(env, NOW, "a@example.com", "pro", LATER);
    expect(await accessFor(env, "u1", "a@example.com", LATER * 1000 + 1)).toEqual({ grant: forever });
    expect([...env.KEYS.data.keys()].filter((name) => name.startsWith("grant:"))).toEqual([]);
  });
  it("gives a dated offer an end in the index", async () => {
    const { env } = await setup();
    const until = Math.floor(Date.now() / 1000) + 86_400;
    await giveByEmail(env, NOW, "a@example.com", "pro", until);
    expect([...env.KEYS.expiration].filter(([name]) => name.startsWith("grant:")).map(([, end]) => end)).toEqual([until]);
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
    expect((await view("u1")).blocked).toBe(false);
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
    expect(await view("u1")).toMatchObject({ plan: null, blocked: true });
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
  it("blocks when the first copy to KV fails", async () => {
    const { env, trial, rates, change } = await setup();
    const key = await trial("u1");
    failPutOnce(env.KEYS, "access:");
    expect(await change("u1", { type: "block" })).toEqual({ ok: true });
    expect((await rates(key)).status).toBe(403);
  });
  it("saves nothing when the copy to KV keeps failing", async () => {
    const { env, change } = await setup();
    await change("u1", { type: "limit", limit: 7 });
    const put = vi.spyOn(env.KEYS, "put").mockRejectedValue(new Error("kv"));
    await expect(change("u1", { type: "block" })).rejects.toThrow();
    put.mockRestore();
    expect(await callAccess(env, "u1")).toEqual({ limit: 7 });
  });
  it("sends a change on a subscription to its account and refuses one that ended", async () => {
    const { env, subs, subscribe, rates, change } = await setup();
    subscribe("sub_1");
    const { key, hash } = await provision(env);
    await callKeyOp(env.CLAIM, "sub_1", { type: "link", hash, uid: "u1", hint: "" });
    expect(await change("sub_1", { type: "block" })).toEqual({ ok: true });
    expect(await callAccess(env, "u1")).toEqual({ blocked: true });
    expect((await rates(key)).status).toBe(403);
    subs.get("sub_1")!.status = "canceled";
    await callSync(env.CLAIM, "sub_1");
    for (const id of ["sub_1", "sub_9"]) {
      expect(await change(id, { type: "free", plan: "pro", until: null })).toMatchObject({ status: 409, error: "no_key" });
      expect(await change(id, { type: "block" })).toMatchObject({ status: 409, error: "no_key" });
      expect(await change(id, { type: "unblock" })).toEqual({ ok: true });
    }
  });
  it("moves live free access and a limit to the account when a key is linked", async () => {
    const { env, subscribe, as, change } = await setup();
    subscribe("sub_1");
    const { key } = await provision(env);
    await callAccess(env, "u1", { grant: { plan: "business", until: 5 } });
    await change("sub_1", { type: "free", plan: "pro", until: LATER });
    await change("sub_1", { type: "limit", limit: 9 });
    const listed = globalThis.fetch;
    vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) =>
      String(input).includes("/v1/customers/") ? Response.json({ email: "u1@example.com" }) : listed(input, init),
    );
    expect((await as("u1", "/v1/account/link", "POST", undefined, { key })).status).toBe(200);
    expect(await callAccess(env, "u1")).toEqual({ limit: 9, grant: { plan: "pro", until: LATER } });
    expect(await callAccess(env, "sub_1")).toEqual({});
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
    expect(await change("grant_abc", { type: "block" })).toMatchObject({ status: 400 });
    expect(await change("u5", { type: "free", plan: "pro", until: 9e12 })).toMatchObject({ status: 400 });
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
    const list = await listCustomers(env, NOW);
    const by = Object.fromEntries(list.customers.map((one) => [one.id, one]));
    expect(Object.keys(by).sort()).toEqual(["sub_1", "u1", "u2"]);
    expect(by.sub_1).toMatchObject({ status: "late", email: "sub_1@example.com", plan: "starter", uid: null });
    expect(by.u2).toMatchObject({ status: "nokey", email: "sub_2@example.com" });
    expect(by.u1).toMatchObject({ status: "active", plan: "trial", lifetime: true, limit: 5, usage: { today: 1 } });
    const sent = JSON.stringify(list);
    for (const secret of [key, paid.key, paid.hash]) expect(sent).not.toContain(secret);
  });
  it("does not call an ended customer without an account free", async () => {
    const { env, subs, subscribe, change } = await setup();
    subscribe("sub_1");
    await provision(env);
    await change("sub_1", { type: "free", plan: "pro", until: null });
    subs.get("sub_1")!.status = "canceled";
    await callSync(env.CLAIM, "sub_1");
    expect((await listCustomers(env, NOW)).customers).toMatchObject([{ id: "sub_1", status: "ended", free: false }]);
  });
  it("says when Stripe has more subscriptions than it read", async () => {
    const { env } = await setup();
    let page = 0;
    const calls = stubFetch([() => Response.json({ has_more: true, data: [{ id: `sub_p${page++}`, status: "canceled", created: 1, customer: { id: "cus_1" } }] })]);
    expect(await listCustomers(env, NOW)).toEqual({ customers: [], truncated: true });
    expect(calls).toHaveLength(5);
    expect(calls[4].url).toContain("starting_after=sub_p3");
  });
  it("shows a paid order without a key instead of the trial", async () => {
    const { env, subscribe, trial } = await setup();
    await trial("u1");
    subscribe("sub_1", "active", "u1");
    expect((await listCustomers(env, NOW)).customers).toMatchObject([{ id: "u1", status: "nokey" }]);
  });
  it("does not read keys that were replaced", async () => {
    const { env, trial, change } = await setup();
    await trial("u1");
    const [old] = [...env.KEYS.data.keys()].filter((name) => name.startsWith("key:"));
    await change("u1", { type: "replaceKey" });
    const get = vi.spyOn(env.KEYS, "get");
    expect((await listCustomers(env, NOW)).customers).toHaveLength(1);
    expect(get.mock.calls.map(([name]) => name)).not.toContain(old);
  });
  it("is not reachable over the web", async () => {
    const { env, deps } = await setup();
    for (const path of ["/v1/admin", "/v1/admin/list", "/admin"]) expect((await handle(api(path), env, deps)).status).toBeGreaterThanOrEqual(400);
  });
  it("passes changes through the entry", async () => {
    const { env } = await setup();
    const entry = new AdminApi(undefined as never, env);
    expect(await entry.list()).toEqual({ customers: [], truncated: false });
    expect(await entry.change("u1", { type: "block" })).toEqual({ ok: true });
    expect(await entry.giveByEmail("a@example.com", "pro", null)).toEqual({ ok: true });
    expect(await entry.cancelByEmail("a@example.com")).toEqual({ ok: true });
  });
});
