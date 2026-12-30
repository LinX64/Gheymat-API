import { afterEach, describe, expect, it, vi } from "vitest";
import { applyDaily, peekDaily } from "../src/daily";
import { handle } from "../src/index";
import { shapeRate } from "../src/shape";
import { FORECAST, HISTORY, ISSUED, LATEST, NOW, api, feedFetch, makeDeps, makeEnv, provision, seal, stubFetch } from "./helpers";

afterEach(() => vi.unstubAllGlobals());

const FORBIDDEN = ["source", "sourceModified", "signals", "reason", "url", "title", "headline", "track", "method", "error", "flag", "fetchedAt"];

function keysOf(value: unknown, out = new Set<string>()): Set<string> {
  if (Array.isArray(value)) for (const v of value) keysOf(v, out);
  else if (value && typeof value === "object") {
    for (const [k, v] of Object.entries(value)) {
      out.add(k);
      keysOf(v, out);
    }
  }
  return out;
}

const feed = () =>
  feedFetch({
    "v1/latest": { doc: LATEST },
    "v1/history/usd": { doc: HISTORY },
    "v1/ai/forecast/usd": { doc: FORECAST },
  });

async function setup(plan = "pro", status = "active") {
  const env = makeEnv();
  const deps = makeDeps();
  const calls = stubFetch([feed()]);
  const { key, hash } = await provision(env, plan, status);
  return { env, deps, calls, key, hash };
}

describe("authentication", () => {
  it("401 missing_key", async () => {
    const { env, deps } = await setup();
    const res = await handle(api("/v1/rates"), env, deps);
    expect([res.status, await res.json()]).toEqual([401, { error: "missing_key" }]);
  });
  it("401 invalid_key for unknown and malformed keys", async () => {
    const { env, deps } = await setup();
    for (const k of ["gdk_unknown", "nope", `gdk_${"a".repeat(80)}`]) {
      const res = await handle(api("/v1/rates", k), env, deps);
      expect([res.status, await res.json()]).toEqual([401, { error: "invalid_key" }]);
    }
  });
  it("403 disabled_key for revoked and disabled keys", async () => {
    for (const status of ["revoked", "disabled"]) {
      const { env, deps, key } = await setup("pro", status);
      const res = await handle(api("/v1/rates", key), env, deps);
      expect([res.status, await res.json()]).toEqual([403, { error: "disabled_key" }]);
    }
  });
  it("stores only the hash of the key", async () => {
    const { env, key } = await setup();
    expect([...env.KEYS.data.keys()].some((k) => k.includes(key))).toBe(false);
    expect([...env.KEYS.data.values()].some((v) => v.includes(key))).toBe(false);
  });
});

describe("data endpoints", () => {
  it("rates list is allowlisted", async () => {
    const { env, deps, key } = await setup();
    const res = await handle(api("/v1/rates", key), env, deps);
    expect(res.status).toBe(200);
    expect(res.headers.get("access-control-allow-origin")).toBeNull();
    const body = (await res.json()) as { updatedAt: string; stale: boolean; rates: Record<string, unknown>[] };
    expect(body.updatedAt).toBe(new Date(ISSUED * 1000).toISOString().replace(".000Z", "Z"));
    expect(body.stale).toBe(false);
    expect(Object.keys(body.rates[0])).toEqual([
      "code", "kind", "unit", "quote", "buy", "sell", "price", "usdPrice", "tomanPrice", "computed", "en", "fa", "icon", "updatedAt",
    ]);
    expect(body.rates[1].computed).toBe(true);
    for (const f of FORBIDDEN) expect(keysOf(body).has(f)).toBe(false);
    expect(JSON.stringify(body)).not.toContain("hidden-source");
  });
  it("gives each rate and its history the full icon URL, or null", async () => {
    const { env, deps, key } = await setup();
    const read = async (path: string) => (await (await handle(api(path, key), env, deps)).json()) as any;
    const us = "https://api.gheymatapp.com/icons/flags/1/us.png";
    expect((await read("/v1/rates")).rates.map((r: { icon: unknown }) => r.icon)).toEqual([us, null]);
    expect((await read("/v1/rates/usd")).rate.icon).toBe(us);
    expect((await read("/v1/history/usd")).icon).toBe(us);
    expect(await read("/v1/forecast/usd")).not.toHaveProperty("icon");
  });
  it("passes on only a flag path of the feed", () => {
    const icon = (value: unknown) => shapeRate({ code: "usd", icon: value }, "x")?.icon;
    expect(icon("/icons/flags/1/eu.png")).toBe("https://api.gheymatapp.com/icons/flags/1/eu.png");
    for (const bad of [
      undefined, null, 7, "", "us.png", "//evil.example/us.png", "https://evil.example/icons/flags/1/us.png",
      "/icons/flags/1/US.png", "/icons/flags/1/usa.png", "/icons/flags/2/us.png", "/icons/flags/1/../us.png",
      "/icons/flags/1/us.png?x=1", "/icons/flags/1/us.png\n", "x/icons/flags/1/us.png", ["/icons/flags/1/us.png"],
    ]) expect([bad, icon(bad)]).toEqual([bad, null]);
  });
  it("single rate and unknown code", async () => {
    const { env, deps, key } = await setup();
    const ok = await handle(api("/v1/rates/btc", key), env, deps);
    expect(((await ok.json()) as { rate: { code: string } }).rate.code).toBe("btc");
    const missing = await handle(api("/v1/rates/zzz", key), env, deps);
    expect([missing.status, await missing.json()]).toEqual([404, { error: "unknown_code" }]);
    const bad = await handle(api("/v1/rates/..%2Fx", key), env, deps);
    expect(bad.status).toBe(404);
  });
  it("history is allowlisted and honours days", async () => {
    const { env, deps, key } = await setup();
    const res = await handle(api("/v1/history/usd?days=2", key), env, deps);
    const body = (await res.json()) as { code: string; days: number; points: Record<string, unknown>[] };
    expect(body.days).toBe(2);
    expect(body.points).toEqual([{ date: "2026-10-14", price: 2 }, { date: "2026-10-15", price: 3 }]);
    const all = (await (await handle(api("/v1/history/usd?days=zzz", key), env, deps)).json()) as { points: Record<string, unknown>[] };
    expect(all.points[0]).toEqual({ date: "2026-10-13", price: 1, buy: 1, sell: 2 });
    for (const f of FORBIDDEN) expect(keysOf(body).has(f)).toBe(false);
  });
  it("forecast is allowlisted", async () => {
    const { env, deps, key } = await setup();
    const body = await (await handle(api("/v1/forecast/usd", key), env, deps)).json();
    expect(Object.keys(body as object)).toEqual([
      "code", "generatedAt", "basis", "horizonDays", "target", "likely", "low", "high", "coverage", "updatedAt", "stale",
    ]);
    for (const f of FORBIDDEN) expect(keysOf(body).has(f)).toBe(false);
  });
  it("code missing from the feed is unknown_code, document missing is too", async () => {
    const { env, deps, key } = await setup();
    const res = await handle(api("/v1/forecast/btc", key), env, deps);
    expect([res.status, await res.json()]).toEqual([404, { error: "unknown_code" }]);
  });
  it("unknown routes and methods", async () => {
    const { env, deps, key } = await setup();
    for (const [path, method] of [["/v1/brief", "GET"], ["/v1/news", "GET"], ["/v1/rates", "POST"], ["/other", "GET"]]) {
      const res = await handle(api(path, key, { method }), env, deps);
      expect(res.status).toBe(404);
    }
  });
  it("marks old documents stale instead of rejecting them", async () => {
    const env = makeEnv();
    const deps = makeDeps(NOW + 3 * 3600 * 1000);
    stubFetch([feed()]);
    const { key } = await provision(env, "pro");
    const body = (await (await handle(api("/v1/rates", key), env, deps)).json()) as { stale: boolean };
    expect(body.stale).toBe(true);
  });
  it("503 when the feed fails verification or is unreachable", async () => {
    const env = makeEnv();
    const deps = makeDeps();
    const { key } = await provision(env, "pro");
    stubFetch([feedFetch({ "v1/latest": { doc: LATEST, envelope: { ...seal("v1/latest", LATEST), kid: 5 } } })]);
    const res = await handle(api("/v1/rates", key), env, deps);
    expect([res.status, await res.json()]).toEqual([503, { error: "data_unavailable" }]);
    stubFetch([feedFetch({ "v1/latest": { status: 500 } })]);
    expect((await handle(api("/v1/rates", key), env, makeDeps())).status).toBe(503);
  });
  it("serves a verified document when the rollback marker write fails", async () => {
    const env = makeEnv();
    const { key } = await provision(env, "pro");
    const put = env.KEYS.put.bind(env.KEYS);
    env.KEYS.put = (name: string, value: string) =>
      name.startsWith("seen:") ? Promise.reject(new Error("429")) : put(name, value);
    stubFetch([feedFetch({ "v1/latest": { doc: LATEST } })]);
    expect((await handle(api("/v1/rates", key), env, makeDeps())).status).toBe(200);
  });
  it("rejects a rolled-back envelope using the stored issued", async () => {
    const env = makeEnv();
    const { key } = await provision(env, "pro");
    stubFetch([feedFetch({ "v1/latest": { doc: LATEST } })]);
    expect((await handle(api("/v1/rates", key), env, makeDeps())).status).toBe(200);
    expect(env.KEYS.data.get("seen:v1/latest")).toBe(String(ISSUED));
    stubFetch([feedFetch({ "v1/latest": { envelope: seal("v1/latest", LATEST, ISSUED - 10) } })]);
    expect((await handle(api("/v1/rates", key), env, makeDeps())).status).toBe(503);
  });
  it("caches parsed documents for the TTL", async () => {
    const { env, deps, calls, key } = await setup();
    await handle(api("/v1/rates", key), env, deps);
    await handle(api("/v1/rates", key), env, deps);
    expect(calls.filter((c) => c.url.startsWith("https://feed.test/")).length).toBe(1);
  });
});

describe("daily limits", () => {
  it("allows exactly the limit, then 429 with headers", async () => {
    const { env, deps, key } = await setup("starter");
    for (let i = 1; i <= 3; i++) {
      const res = await handle(api("/v1/rates", key), env, deps);
      expect(res.status).toBe(200);
      expect(res.headers.get("x-ratelimit-limit")).toBe("3");
      expect(res.headers.get("x-ratelimit-remaining")).toBe(String(3 - i));
    }
    const res = await handle(api("/v1/rates", key), env, deps);
    expect([res.status, await res.json()]).toEqual([429, { error: "daily_limit" }]);
    const reset = Math.floor(Date.UTC(2026, 9, 16) / 1000);
    expect(res.headers.get("x-ratelimit-reset")).toBe(String(reset));
    expect(res.headers.get("retry-after")).toBe(String(reset - Math.floor(NOW / 1000)));
  });
  it("resets at the UTC midnight, not at the first hit", async () => {
    const { env, deps, key } = await setup("starter");
    deps.clock.t = Date.UTC(2026, 9, 15, 23, 59, 0);
    for (let i = 0; i < 3; i++) await handle(api("/v1/rates", key), env, deps);
    expect((await handle(api("/v1/rates", key), env, deps)).status).toBe(429);
    deps.clock.t = Date.UTC(2026, 9, 16, 0, 0, 1);
    const res = await handle(api("/v1/rates", key), env, deps);
    expect(res.status).toBe(200);
    expect(res.headers.get("x-ratelimit-remaining")).toBe("2");
  });
});

describe("what counts against the quota", () => {
  it("does not debit when the feed is down or missing", async () => {
    const env = makeEnv();
    const { key } = await provision(env, "starter");
    stubFetch([feedFetch({ "v1/latest": { status: 500 } })]);
    for (let i = 0; i < 5; i++) expect((await handle(api("/v1/rates", key), env, makeDeps())).status).toBe(503);
    stubFetch([feedFetch({})]);
    for (let i = 0; i < 5; i++) expect((await handle(api("/v1/rates", key), env, makeDeps())).status).toBe(404);
    stubFetch([feed()]);
    const res = await handle(api("/v1/rates", key), env, makeDeps());
    expect(res.headers.get("x-ratelimit-remaining")).toBe("2");
  });
  it("debits unknown and missing code lookups", async () => {
    const { env, deps, key } = await setup("starter");
    for (const [path, remaining] of [["/v1/rates/zzz", "2"], ["/v1/forecast/btc", "1"], ["/v1/history/zzz", "0"]]) {
      const res = await handle(api(path, key), env, deps);
      expect([res.status, await res.json()]).toEqual([404, { error: "unknown_code" }]);
      expect(res.headers.get("x-ratelimit-remaining")).toBe(remaining);
    }
    const res = await handle(api("/v1/rates/zzz", key), env, deps);
    expect([res.status, await res.json()]).toEqual([429, { error: "daily_limit" }]);
  });
});

describe("daily counter day", () => {
  it("counts a late request from an earlier day on the newer day", () => {
    const stored = { day: "2026-10-16", count: 2 };
    const late = applyDaily(stored, "2026-10-15", 5);
    expect(late.next).toMatchObject({ day: "2026-10-16", count: 3 });
    expect(applyDaily(late.next, "2026-10-16", 5).next).toMatchObject({ day: "2026-10-16", count: 4 });
  });
  it("refuses a late request when the newer day is full and resets only for a newer day", () => {
    const full = { day: "2026-10-16", count: 3 };
    expect(applyDaily(full, "2026-10-15", 3).result).toEqual({ ok: false, remaining: 0, limit: 3 });
    expect(peekDaily(full, "2026-10-15", 3)).toEqual({ ok: false, remaining: 0, limit: 3 });
    expect(peekDaily(full, "2026-10-17", 3)).toEqual({ ok: true, remaining: 3, limit: 3 });
    expect(applyDaily(full, "2026-10-17", 3).next).toMatchObject({ day: "2026-10-17", count: 1 });
  });
});

describe("quota before loading", () => {
  const stored = (env: ReturnType<typeof makeEnv>, hash: string) =>
    (env.DAILY as unknown as { stores: Map<string, Map<string, unknown>> }).stores.get(hash)!.get("d");

  it("loads nothing for a key with no quota left", async () => {
    const { env, deps, key, hash } = await setup("starter");
    for (let i = 0; i < 3; i++) await handle(api("/v1/rates", key), env, deps);
    const calls = stubFetch([feed()]);
    for (let i = 0; i < 2; i++) {
      const res = await handle(api("/v1/history/btc", key), env, makeDeps());
      expect([res.status, await res.json()]).toEqual([429, { error: "daily_limit" }]);
      expect(res.headers.get("x-ratelimit-remaining")).toBe("0");
      expect(res.headers.get("retry-after")).not.toBeNull();
    }
    expect(calls.filter((c) => c.url.startsWith("https://feed.test/"))).toHaveLength(0);
    expect(stored(env, hash)).toMatchObject({ day: "2026-10-15", count: 3 });
  });

  it("does not serve past the limit when the last unit is taken while loading", async () => {
    const { env, deps, key, hash } = await setup("starter");
    for (let i = 0; i < 2; i++) await handle(api("/v1/rates", key), env, deps);
    const serveFeed = feed();
    let release = () => {};
    let started = () => {};
    const gate = new Promise<void>((resolve) => (release = resolve));
    const loading = new Promise<void>((resolve) => (started = resolve));
    stubFetch([
      async (url) => {
        started();
        await gate;
        return serveFeed(url);
      },
    ]);
    const slow = handle(api("/v1/history/usd", key), env, deps);
    await loading;
    expect((await handle(api("/v1/rates", key), env, deps)).status).toBe(200);
    release();
    const res = await slow;
    expect([res.status, await res.json()]).toEqual([429, { error: "daily_limit" }]);
    expect(stored(env, hash)).toMatchObject({ day: "2026-10-15", count: 3 });
  });
});

describe("key format and failure limiter", () => {
  it("rejects a malformed key without reading the key store", async () => {
    const { env, deps } = await setup();
    const get = vi.spyOn(env.KEYS, "get");
    for (const k of ["gdk_short", `gdk_${"a".repeat(44)}`, `gdk_${"a".repeat(42)}!`, "x".repeat(47)]) {
      const res = await handle(api("/v1/rates", k), env, deps);
      expect([res.status, await res.json()]).toEqual([401, { error: "invalid_key" }]);
    }
    expect(get).not.toHaveBeenCalled();
  });
  it("answers 429 after 60 failures in a minute from one IP and counts only 401 and 403", async () => {
    const { env, deps, key } = await setup();
    const ip = { "cf-connecting-ip": "9.9.9.9" };
    for (let i = 0; i < 100; i++) expect((await handle(api("/v1/rates", key, { headers: ip }), env, deps)).status).toBe(200);
    for (let i = 0; i < 60; i++) expect((await handle(api("/v1/rates", "gdk_bad", { headers: ip }), env, deps)).status).toBe(401);
    const blocked = await handle(api("/v1/rates", "gdk_bad", { headers: ip }), env, deps);
    expect([blocked.status, await blocked.json()]).toEqual([429, { error: "too_many_requests" }]);
    const other = await handle(api("/v1/rates", "gdk_bad", { headers: { "cf-connecting-ip": "9.9.9.8" } }), env, deps);
    expect(other.status).toBe(401);
  });
  it("serves a valid key regardless of failed requests", async () => {
    const { env, deps, key } = await setup();
    const ip = { "cf-connecting-ip": "9.9.9.6" };
    for (let i = 0; i < 60; i++) expect((await handle(api("/v1/rates", "gdk_bad", { headers: ip }), env, deps)).status).toBe(401);
    expect((await handle(api("/v1/rates", "gdk_bad", { headers: ip }), env, deps)).status).toBe(429);
    expect((await handle(api("/v1/rates", key, { headers: ip }), env, deps)).status).toBe(200);
  });
  it("still answers 429 for a well-formed unknown key from a blocked IP", async () => {
    const { env, deps } = await setup();
    const ip = { "cf-connecting-ip": "9.9.9.5" };
    const unknown = `gdk_${"a".repeat(43)}`;
    for (let i = 0; i < 60; i++) expect((await handle(api("/v1/rates", unknown, { headers: ip }), env, deps)).status).toBe(401);
    expect((await handle(api("/v1/rates", unknown, { headers: ip }), env, deps)).status).toBe(429);
  });
  it("counts disabled keys as failures too", async () => {
    const { env, deps, key } = await setup("pro", "disabled");
    const ip = { "cf-connecting-ip": "9.9.9.7" };
    for (let i = 0; i < 60; i++) expect((await handle(api("/v1/rates", key, { headers: ip }), env, deps)).status).toBe(403);
    expect((await handle(api("/v1/rates", key, { headers: ip }), env, deps)).status).toBe(429);
  });
});

describe("feed fetch bounds", () => {
  it("passes a timeout signal and refuses an oversized body", async () => {
    const env = makeEnv();
    const { key } = await provision(env, "pro");
    const calls = stubFetch([feed()]);
    await handle(api("/v1/rates", key), env, makeDeps());
    expect(calls.find((c) => c.url.startsWith("https://feed.test/"))!.init!.signal).toBeInstanceOf(AbortSignal);
    stubFetch([(url) => (url.startsWith("https://feed.test/") ? new Response("x".repeat(2 * 1024 * 1024 + 10)) : null)]);
    const res = await handle(api("/v1/rates", key), env, makeDeps());
    expect([res.status, await res.json()]).toEqual([503, { error: "data_unavailable" }]);
  });
  it("refuses a body that grows past the cap without a declared length", async () => {
    const env = makeEnv();
    const { key } = await provision(env, "pro");
    const chunk = new Uint8Array(512 * 1024).fill(120);
    const stream = new ReadableStream({
      pull(controller) {
        controller.enqueue(chunk);
      },
    });
    stubFetch([(url) => (url.startsWith("https://feed.test/") ? new Response(stream) : null)]);
    expect((await handle(api("/v1/rates", key), env, makeDeps())).status).toBe(503);
  });
});

describe("browser CORS on data endpoints", () => {
  const SITE = "https://gheymatapp.com";
  const PATHS = ["/v1/rates", "/v1/rates/usd", "/v1/history/usd", "/v1/forecast/usd"];

  it("answers the preflight for an allowed origin with 204 and no credentials", async () => {
    const { env, deps } = await setup();
    for (const path of PATHS) {
      const res = await handle(
        api(path, undefined, { method: "OPTIONS", headers: { origin: SITE, "access-control-request-headers": "authorization" } }),
        env,
        deps,
      );
      expect(res.status).toBe(204);
      expect(res.headers.get("access-control-allow-origin")).toBe(SITE);
      expect(res.headers.get("access-control-allow-headers")).toBe("authorization");
      expect(res.headers.get("access-control-allow-methods")).toBe("GET, OPTIONS");
      expect(res.headers.get("access-control-allow-credentials")).toBeNull();
      expect(res.headers.get("vary")).toBe("origin");
    }
  });

  it("refuses the preflight for other origins and for unknown routes", async () => {
    const { env, deps } = await setup();
    const evil = await handle(api("/v1/rates", undefined, { method: "OPTIONS", headers: { origin: "https://evil.example" } }), env, deps);
    expect([evil.status, evil.headers.get("access-control-allow-origin")]).toEqual([403, null]);
    const none = await handle(api("/v1/rates", undefined, { method: "OPTIONS" }), env, deps);
    expect(none.status).toBe(403);
    const unknown = await handle(api("/v1/nope", undefined, { method: "OPTIONS", headers: { origin: SITE } }), env, deps);
    expect([unknown.status, unknown.headers.get("access-control-allow-origin")]).toEqual([404, null]);
  });

  it("adds CORS and exposes the quota headers on served data", async () => {
    const { env, deps, key } = await setup();
    for (const origin of [SITE, "https://www.gheymatapp.com"]) {
      const res = await handle(api("/v1/rates/usd", key, { headers: { origin } }), env, deps);
      expect(res.status).toBe(200);
      expect(res.headers.get("access-control-allow-origin")).toBe(origin);
      expect(res.headers.get("access-control-expose-headers")).toBe("x-ratelimit-limit, x-ratelimit-remaining, x-ratelimit-reset, retry-after");
      expect(res.headers.get("vary")).toBe("origin");
      expect(res.headers.get("access-control-allow-credentials")).toBeNull();
    }
  });

  it("adds CORS to error responses so the page can read them", async () => {
    const { env, deps } = await setup();
    const res = await handle(api("/v1/rates", undefined, { headers: { origin: SITE } }), env, deps);
    expect([res.status, res.headers.get("access-control-allow-origin")]).toEqual([401, SITE]);
  });

  it("sends no CORS headers for other origins or server callers", async () => {
    const { env, deps, key } = await setup();
    const variants: Record<string, string>[] = [{ origin: "https://evil.example" }, {}];
    for (const headers of variants) {
      const res = await handle(api("/v1/rates/usd", key, { headers }), env, deps);
      expect(res.status).toBe(200);
      expect(res.headers.get("access-control-allow-origin")).toBeNull();
    }
  });
});

describe("unexpected errors", () => {
  it("answers 503 data_unavailable with CORS when the key store throws", async () => {
    const { env, deps, key } = await setup();
    env.KEYS.get = () => Promise.reject(new Error("kv down"));
    const res = await handle(api("/v1/rates", key, { headers: { origin: "https://gheymatapp.com" } }), env, deps);
    expect([res.status, await res.json()]).toEqual([503, { error: "data_unavailable" }]);
    expect(res.headers.get("access-control-allow-origin")).toBe("https://gheymatapp.com");
  });
  it("writes no log line for a data route, so the asked code is never stored", async () => {
    const { env, deps, key } = await setup();
    env.KEYS.get = () => Promise.reject(new Error("kv down"));
    const log = vi.spyOn(console, "log").mockImplementation(() => undefined);
    expect((await handle(api("/v1/rates/usd", key), env, deps)).status).toBe(503);
    expect(log).not.toHaveBeenCalled();
    expect((await handle(api("/v1/rates", key), env, deps)).status).toBe(503);
    expect(log).toHaveBeenCalledWith("request_failed Error");
    log.mockRestore();
  });
  it("keeps a 5xx on the webhook route when reading the body throws", async () => {
    const body = new ReadableStream({ pull: () => Promise.reject(new Error("stream")) });
    const request = new Request("https://data.test/v1/stripe/webhook", { method: "POST", body, duplex: "half" } as RequestInit);
    const res = await handle(request, makeEnv(), makeDeps());
    expect([res.status, await res.json()]).toEqual([503, { error: "data_unavailable" }]);
  });
});
