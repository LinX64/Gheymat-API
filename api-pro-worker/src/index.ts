import { callAccountOp, callClaim, callRegister, ClaimSession } from "./claim";
import { hasPaidKey, handleAccount, signedIn, accountCors } from "./account";
import { cachedAccess, callAccess, entitlement, ownerOf } from "./access";
import { AdminApi } from "./admin-entry";
import { callDaily, DailyCounter } from "./daily";
import type { Deps, Env } from "./env";
import { googleKeys } from "./firebase";
import { FeedNotFound, FeedUnavailable, isStale, loadFeed } from "./feed";
import { fail, json, readCapped } from "./http";
import { ipBucket, listAllows } from "./ip";
import { lookupKey, meterOf, nextUtcMidnight, refuse, sha256Hex, type Tier, utcDay } from "./keys";
import { callLimiter, RateLimiter } from "./limiter";
import { handleMcp } from "./mcp";
import spec from "../openapi.json";
import { isoFromIssued, shapeForecast, shapeHistory, shapeRates } from "./shape";
import { createCheckoutSession, expireSession, verifyWebhook } from "./stripe";
import { twoStepGate } from "./two-step";
import { handleEvent } from "./webhook";

export { AdminApi, ClaimSession, DailyCounter, RateLimiter };

const MAX_CHECKOUT_BODY = 4096;
const MAX_WEBHOOK_BODY = 512 * 1024;
const MAX_EMAIL = 254;
const MAX_USE_CASE = 500;
const MAX_CLAIM_BODY = 1024;
const IP_WINDOW_MS = 10 * 60 * 1000;
const CHECKOUT_IP_LIMIT = 10;
const CLAIM_IP_LIMIT = 60;
const MINUTE_MS = 60 * 1000;
const FAILURE_LIMIT = 60;
const DEFAULT_DAYS = 30;
const MAX_DAYS = 365;
const CODE = /^[a-z0-9_-]{1,32}$/;
const NONCE = /^[A-Za-z0-9_-]{43}$/;
const SESSION_ID = /^cs_[A-Za-z0-9_]{8,200}$/;
const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

function allowedOrigin(request: Request, env: Env): string | null {
  const origin = request.headers.get("origin");
  if (!origin) return null;
  return env.ALLOWED_ORIGINS.split(",").map((o) => o.trim()).includes(origin) ? origin : null;
}

function corsHeaders(origin: string): Record<string, string> {
  return {
    "access-control-allow-origin": origin,
    "access-control-allow-methods": "GET, POST, OPTIONS",
    "access-control-allow-headers": "authorization, content-type, x-gheymat-proof",
    "access-control-max-age": "600",
    vary: "origin",
  };
}

function clientBucket(request: Request): string {
  return ipBucket(request.headers.get("cf-connecting-ip") ?? "unknown");
}

async function ipAllowed(request: Request, env: Env, scope: string, limit: number): Promise<boolean> {
  const hit = await callLimiter(env.LIMITER, `${scope}:${clientBucket(request)}`, "hit", limit, IP_WINDOW_MS);
  return hit.ok;
}

async function handleCheckout(request: Request, env: Env, deps: Deps): Promise<Response> {
  const origin = allowedOrigin(request, env);
  if (!origin) return fail(403, "forbidden_origin");
  const cors = corsHeaders(origin);
  if (request.method === "OPTIONS") return new Response(null, { status: 204, headers: cors });
  if (request.method !== "POST") return fail(405, "method_not_allowed", cors);
  if (!(await ipAllowed(request, env, "checkout", CHECKOUT_IP_LIMIT))) return fail(429, "too_many_requests", cors);
  const accounts = env.ACCOUNTS === "on";
  const buyer = accounts && request.headers.has("authorization") ? await signedIn(request, env, deps, cors) : null;
  if (buyer instanceof Response) return buyer;
  const gate = buyer === null ? null : await twoStepGate(request, env, deps, buyer.uid, cors);
  if (gate instanceof Response) return gate;
  if (accounts && buyer === null && env.ACCOUNT_REQUIRED === "on") return fail(401, "account_required", cors);
  if (buyer !== null && (await hasPaidKey(env, buyer.uid))) return fail(409, "already_linked", cors);
  if (buyer !== null && (await callAccess(env, buyer.uid)).blocked) return fail(403, "disabled_key", cors);
  const raw = await readCapped(request, MAX_CHECKOUT_BODY);
  if (raw === null) return fail(413, "payload_too_large", cors);
  let body: unknown;
  try {
    body = JSON.parse(raw);
  } catch {
    return fail(400, "bad_request", cors);
  }
  if (typeof body !== "object" || body === null) return fail(400, "bad_request", cors);
  const { email, tier, useCase, nonce } = body as Record<string, unknown>;
  if (typeof email !== "string" || email.length > MAX_EMAIL || !EMAIL.test(email)) return fail(400, "bad_request", cors);
  if (tier !== "starter" && tier !== "pro") return fail(400, "bad_request", cors);
  if (useCase !== undefined && (typeof useCase !== "string" || useCase.length > MAX_USE_CASE)) {
    return fail(400, "bad_request", cors);
  }
  if (typeof nonce !== "string" || !NONCE.test(nonce)) return fail(400, "bad_request", cors);
  const price = tier === "starter" ? env.PRICE_STARTER : env.PRICE_PRO;
  if (!price) return fail(503, "data_unavailable", cors);
  try {
    const claimHash = await sha256Hex(nonce);
    const checkout = { email: buyer?.email ?? email, tier: tier as Tier, useCase: useCase || undefined, claimHash, uid: buyer?.uid };
    const { id, url } = await createCheckoutSession(env, checkout, price);
    if (buyer !== null) {
      const started = await callAccountOp(env.CLAIM, buyer.uid, { op: "checkout", session: id }).catch(() => refuse(503, "data_unavailable"));
      if (!started.ok) {
        await expireSession(env, id).catch(() => undefined);
        return fail(started.status, started.error, cors);
      }
    }
    const registered = await callRegister(env.CLAIM, id, claimHash);
    if (!registered.ok) return fail(503, "data_unavailable", cors);
    return json(200, { url }, cors);
  } catch (error) {
    const detail = (error as { code?: unknown }).code;
    console.log(`checkout_failed ${typeof detail === "string" ? detail : error instanceof Error ? error.name : "unknown"}`);
    return fail(503, "data_unavailable", cors);
  }
}

async function handleClaim(request: Request, env: Env): Promise<Response> {
  const origin = allowedOrigin(request, env);
  if (!origin) return fail(403, "forbidden_origin");
  const cors = corsHeaders(origin);
  if (request.method === "OPTIONS") return new Response(null, { status: 204, headers: cors });
  if (request.method !== "POST") return fail(405, "method_not_allowed", cors);
  if (!(await ipAllowed(request, env, "claim", CLAIM_IP_LIMIT))) return fail(429, "too_many_requests", cors);
  const raw = await readCapped(request, MAX_CLAIM_BODY);
  if (raw === null) return fail(413, "payload_too_large", cors);
  let body: unknown;
  try {
    body = JSON.parse(raw);
  } catch {
    return fail(400, "bad_request", cors);
  }
  if (typeof body !== "object" || body === null) return fail(400, "bad_request", cors);
  const { session_id: sessionId, nonce } = body as Record<string, unknown>;
  if (typeof sessionId !== "string" || !SESSION_ID.test(sessionId)) return fail(400, "bad_request", cors);
  if (typeof nonce !== "string" || !NONCE.test(nonce)) return fail(403, "forbidden", cors);
  const res = await callClaim(env.CLAIM, sessionId, nonce);
  return json(res.status, await res.json(), cors);
}

async function handleWebhook(request: Request, env: Env, deps: Deps): Promise<Response> {
  if (request.method !== "POST") return fail(405, "method_not_allowed");
  const raw = await readCapped(request, MAX_WEBHOOK_BODY);
  if (raw === null) return fail(413, "payload_too_large");
  if (!verifyWebhook(raw, request.headers.get("stripe-signature"), env.STRIPE_WEBHOOK_SECRET, deps.now())) {
    return fail(400, "invalid_signature");
  }
  let event: Parameters<typeof handleEvent>[1];
  try {
    event = JSON.parse(raw);
  } catch {
    return fail(400, "bad_request");
  }
  try {
    return json(200, { received: true, result: await handleEvent(env, event) });
  } catch (error) {
    console.log(`webhook_failed ${error instanceof Error ? error.name : "unknown"}`);
    return fail(500, "internal_error");
  }
}

function parseDays(raw: string | null): number {
  const parsed = Number.parseInt(raw ?? "", 10);
  if (!Number.isInteger(parsed)) return DEFAULT_DAYS;
  return Math.min(Math.max(parsed, 1), MAX_DAYS);
}

function dataCorsHeaders(origin: string): Record<string, string> {
  return {
    "access-control-allow-origin": origin,
    "access-control-allow-methods": "GET, OPTIONS",
    "access-control-allow-headers": "authorization",
    "access-control-expose-headers": "x-ratelimit-limit, x-ratelimit-remaining, x-ratelimit-reset, retry-after",
    "access-control-max-age": "600",
    vary: "origin",
  };
}

function isDataRoute(segments: string[]): boolean {
  const [resource] = segments;
  return (resource === "rates" && segments.length <= 2) || ((resource === "history" || resource === "forecast") && segments.length === 2);
}

async function handleData(request: Request, env: Env, deps: Deps, segments: string[]): Promise<Response> {
  if (!isDataRoute(segments)) return fail(404, "not_found");
  const origin = allowedOrigin(request, env);
  if (request.method === "OPTIONS") {
    return origin ? new Response(null, { status: 204, headers: dataCorsHeaders(origin) }) : fail(403, "forbidden_origin");
  }
  const res = await serveData(request, env, deps, segments);
  if (origin) for (const [name, value] of Object.entries(dataCorsHeaders(origin))) res.headers.set(name, value);
  return res;
}

async function serveData(request: Request, env: Env, deps: Deps, segments: string[]): Promise<Response> {
  const [resource, code] = segments;
  if (request.method !== "GET") return fail(404, "not_found");
  if (code !== undefined && !CODE.test(code)) return fail(404, "unknown_code");

  const failures = `authfail:${clientBucket(request)}`;
  const auth = await lookupKey(request, env);
  const now = deps.now();
  const right = auth.ok ? entitlement(env, auth.record, await cachedAccess(env, ownerOf(auth.record)), now) : null;
  if (!auth.ok || !right?.allowed) {
    const allowed = await callLimiter(env.LIMITER, failures, "hit", FAILURE_LIMIT, MINUTE_MS);
    if (!allowed.ok) return fail(429, "too_many_requests");
    return auth.ok ? fail(403, "disabled_key") : fail(auth.status, auth.error);
  }
  if (!listAllows(auth.record.ips ?? [], request.headers.get("cf-connecting-ip"))) return fail(403, "ip_not_allowed");
  const meter = meterOf(auth.hash, auth.record);
  const { lifetime, limit } = right;
  const reset = String(nextUtcMidnight(now));
  const quota: Record<string, string> = lifetime
    ? { "x-ratelimit-limit": String(limit) }
    : { "x-ratelimit-limit": String(limit), "x-ratelimit-reset": reset };
  const day = utcDay(now);
  const exhausted = (remaining: number) =>
    lifetime
      ? json(402, { error: "trial_exhausted", plans: `${env.SITE_URL}/api` }, { ...quota, "x-ratelimit-remaining": String(remaining) })
      : fail(429, "daily_limit", {
          ...quota,
          "x-ratelimit-remaining": String(remaining),
          "retry-after": String(Math.max(1, Number(reset) - Math.floor(now / 1000))),
        });
  const budget = await callDaily(env.DAILY, meter, "peek", day, limit, lifetime);
  if (!budget.ok) return exhausted(budget.remaining);

  let served: { body: unknown } | { error: string; status: number };
  try {
    served = await serve(env, deps, resource, code, new URL(request.url).searchParams.get("days"));
  } catch (error) {
    if (error instanceof FeedNotFound) return fail(404, "unknown_code", quota);
    if (error instanceof FeedUnavailable) return fail(503, "data_unavailable", quota);
    throw error;
  }
  if ("error" in served && served.status !== 404) return fail(served.status, served.error, quota);

  const counter = await callDaily(env.DAILY, meter, "hit", day, limit, lifetime);
  if (!counter.ok) return exhausted(counter.remaining);
  const counted = { ...quota, "x-ratelimit-remaining": String(counter.remaining) };
  if ("error" in served) return fail(served.status, served.error, counted);
  return json(200, served.body, counted);
}

async function serve(
  env: Env,
  deps: Deps,
  resource: string,
  code: string | undefined,
  days: string | null,
): Promise<{ body: unknown } | { error: string; status: number }> {
  const now = deps.now();
  const latest = await loadFeed(env, "v1/latest", deps.cache, now);
  const updatedAt = isoFromIssued(latest.issued);
  const stale = isStale(latest.issued, now);
  const rates = shapeRates(latest.doc, updatedAt);
  if (rates === null) return { status: 503, error: "data_unavailable" };
  if (resource === "rates" && code === undefined) return { body: { updatedAt, stale, rates } };
  const rate = rates.find((r) => r.code === code);
  if (!rate) return { status: 404, error: "unknown_code" };
  if (resource === "rates") return { body: { updatedAt, stale, rate } };
  const logical = resource === "history" ? `v1/history/${code}` : `v1/ai/forecast/${code}`;
  const feed = await loadFeed(env, logical, deps.cache, now).catch((error) => {
    if (error instanceof FeedNotFound) return null;
    throw error;
  });
  if (feed === null) return { status: 404, error: "unknown_code" };
  const shaped = resource === "history" ? shapeHistory(code as string, feed.doc, parseDays(days)) : shapeForecast(code as string, feed.doc);
  if (shaped === null) return { status: 503, error: "data_unavailable" };
  const icon = resource === "history" ? { icon: rate.icon } : {};
  return { body: { ...shaped, ...icon, updatedAt: isoFromIssued(feed.issued), stale: isStale(feed.issued, now) } };
}

const SPEC_CORS = { "access-control-allow-origin": "*", "access-control-allow-methods": "GET, OPTIONS", "access-control-max-age": "86400" };
const SPEC_HEADERS = { ...SPEC_CORS, "cache-control": "public, max-age=3600" };

function publicSpec(env: Env) {
  if (env.ACCOUNTS === "on") return spec;
  return { ...spec, paths: Object.fromEntries(Object.entries(spec.paths).filter(([path]) => !path.startsWith("/v1/account"))) };
}

function handleSpec(request: Request, env: Env): Response {
  if (request.method === "OPTIONS") return new Response(null, { status: 204, headers: SPEC_CORS });
  if (request.method !== "GET") return fail(405, "method_not_allowed", SPEC_CORS);
  return json(200, publicSpec(env), SPEC_HEADERS);
}

export async function handle(request: Request, env: Env, deps: Deps): Promise<Response> {
  try {
    return await route(request, env, deps);
  } catch (error) {
    const origin = allowedOrigin(request, env);
    const pathname = new URL(request.url).pathname;
    const segments = pathname.split("/").filter(Boolean).slice(1);
    if (!(isDataRoute(segments) && segments.length === 2)) console.log(`request_failed ${error instanceof Error ? error.name : "unknown"}`);
    const cors = origin ? (pathname.startsWith("/v1/checkout") ? corsHeaders(origin) : pathname.startsWith("/v1/account") ? accountCors(origin) : dataCorsHeaders(origin)) : {};
    return fail(503, "data_unavailable", cors);
  }
}

async function route(request: Request, env: Env, deps: Deps): Promise<Response> {
  const segments = new URL(request.url).pathname.split("/").filter(Boolean);
  if (segments[0] !== "v1") return fail(404, "not_found");
  const rest = segments.slice(1);
  const path = rest.join("/");
  if (path === "openapi.json") return handleSpec(request, env);
  if (path === "mcp") return handleMcp(request, env, deps, serveData);
  if (path === "checkout") return handleCheckout(request, env, deps);
  if (rest[0] === "account") return handleAccount(request, env, deps, path, allowedOrigin(request, env), request.headers.get("cf-connecting-ip"));
  if (path === "checkout/claim") return handleClaim(request, env);
  if (path === "stripe/webhook") return handleWebhook(request, env, deps);
  return handleData(request, env, deps, rest);
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const cache = (caches as unknown as { default: Deps["cache"] }).default;
    return handle(request, env, { now: Date.now, cache, keys: googleKeys });
  },
};
