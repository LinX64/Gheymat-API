import { callClaim, ClaimSession } from "./claim";
import { callDaily, DailyCounter } from "./daily";
import type { Deps, Env } from "./env";
import { FeedNotFound, FeedUnavailable, isStale, loadFeed } from "./feed";
import { fail, json, readCapped } from "./http";
import { isTier, limitFor, lookupKey, nextUtcMidnight, utcDay } from "./keys";
import { callLimiter, RateLimiter } from "./limiter";
import { isoFromIssued, shapeForecast, shapeHistory, shapeRates } from "./shape";
import { createCheckoutSession, verifyWebhook } from "./stripe";
import { handleEvent } from "./webhook";

export { ClaimSession, DailyCounter, RateLimiter };

const MAX_CHECKOUT_BODY = 4096;
const MAX_WEBHOOK_BODY = 512 * 1024;
const MAX_EMAIL = 254;
const MAX_USE_CASE = 500;
const IP_LIMIT = 10;
const IP_WINDOW_MS = 10 * 60 * 1000;
const DEFAULT_DAYS = 30;
const MAX_DAYS = 365;
const CODE = /^[a-z0-9_-]{1,32}$/;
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
    "access-control-allow-headers": "content-type",
    "access-control-max-age": "600",
    vary: "origin",
  };
}

async function ipAllowed(request: Request, env: Env, scope: string): Promise<boolean> {
  const ip = request.headers.get("cf-connecting-ip") ?? "unknown";
  const hit = await callLimiter(env.LIMITER, `${scope}:${ip}`, "hit", IP_LIMIT, IP_WINDOW_MS);
  return hit.ok;
}

async function handleCheckout(request: Request, env: Env): Promise<Response> {
  const origin = allowedOrigin(request, env);
  if (!origin) return fail(403, "forbidden_origin");
  const cors = corsHeaders(origin);
  if (request.method === "OPTIONS") return new Response(null, { status: 204, headers: cors });
  if (request.method !== "POST") return fail(405, "method_not_allowed", cors);
  if (!(await ipAllowed(request, env, "checkout"))) return fail(429, "too_many_requests", cors);
  const raw = await readCapped(request, MAX_CHECKOUT_BODY);
  if (raw === null) return fail(413, "payload_too_large", cors);
  let body: unknown;
  try {
    body = JSON.parse(raw);
  } catch {
    return fail(400, "bad_request", cors);
  }
  if (typeof body !== "object" || body === null) return fail(400, "bad_request", cors);
  const { email, tier, useCase } = body as Record<string, unknown>;
  if (typeof email !== "string" || email.length > MAX_EMAIL || !EMAIL.test(email)) return fail(400, "bad_request", cors);
  if (!isTier(tier)) return fail(400, "bad_request", cors);
  if (useCase !== undefined && (typeof useCase !== "string" || useCase.length > MAX_USE_CASE)) {
    return fail(400, "bad_request", cors);
  }
  const price = { starter: env.PRICE_STARTER, pro: env.PRICE_PRO, business: env.PRICE_BUSINESS }[tier];
  if (!price) return fail(503, "data_unavailable", cors);
  try {
    const url = await createCheckoutSession(env, { email, tier, useCase: useCase || undefined }, price);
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
  if (request.method !== "GET") return fail(405, "method_not_allowed", cors);
  const sessionId = new URL(request.url).searchParams.get("session_id") ?? "";
  if (!SESSION_ID.test(sessionId)) return fail(400, "bad_request", cors);
  if (!(await ipAllowed(request, env, "claim"))) return fail(429, "too_many_requests", cors);
  const res = await callClaim(env.CLAIM, sessionId);
  return json(res.status, await res.json(), cors);
}

async function handleWebhook(request: Request, env: Env, deps: Deps): Promise<Response> {
  if (request.method !== "POST") return fail(405, "method_not_allowed");
  const raw = await readCapped(request, MAX_WEBHOOK_BODY);
  if (raw === null) return fail(413, "payload_too_large");
  if (!verifyWebhook(raw, request.headers.get("stripe-signature"), env.STRIPE_WEBHOOK_SECRET, deps.now())) {
    return fail(400, "invalid_signature");
  }
  let event;
  try {
    event = JSON.parse(raw);
  } catch {
    return fail(400, "bad_request");
  }
  try {
    return json(200, { received: true, result: await handleEvent(env, event) });
  } catch {
    return fail(500, "internal_error");
  }
}

function parseDays(raw: string | null): number {
  const parsed = Number.parseInt(raw ?? "", 10);
  if (!Number.isInteger(parsed)) return DEFAULT_DAYS;
  return Math.min(Math.max(parsed, 1), MAX_DAYS);
}

async function handleData(request: Request, env: Env, deps: Deps, segments: string[]): Promise<Response> {
  const [resource, code] = segments;
  const known =
    request.method === "GET" &&
    ((resource === "rates" && segments.length <= 2) ||
      ((resource === "history" || resource === "forecast") && segments.length === 2));
  if (!known) return fail(404, "not_found");
  if (code !== undefined && !CODE.test(code)) return fail(404, "unknown_code");

  const auth = await lookupKey(request, env);
  if (!auth.ok) return fail(auth.status, auth.error);
  const now = deps.now();
  const limit = limitFor(env, auth.record.plan);
  const reset = String(nextUtcMidnight(now));
  const counter = await callDaily(env.DAILY, auth.hash, utcDay(now), limit);
  const quota = {
    "x-ratelimit-limit": String(limit),
    "x-ratelimit-remaining": String(counter.remaining),
    "x-ratelimit-reset": reset,
  };
  if (!counter.ok) {
    return fail(429, "daily_limit", { ...quota, "retry-after": String(Math.max(1, Number(reset) - Math.floor(now / 1000))) });
  }

  try {
    const latest = await loadFeed(env, "v1/latest", deps.cache, now);
    const updatedAt = isoFromIssued(latest.issued);
    const stale = isStale(latest.issued, now);
    const rates = shapeRates(latest.doc, updatedAt);
    if (rates === null) return fail(503, "data_unavailable", quota);
    if (resource === "rates" && code === undefined) return json(200, { updatedAt, stale, rates }, quota);
    const rate = rates.find((r) => r.code === code);
    if (!rate) return fail(404, "unknown_code", quota);
    if (resource === "rates") return json(200, { updatedAt, stale, rate }, quota);
    const logical = resource === "history" ? `v1/history/${code}` : `v1/ai/forecast/${code}`;
    const feed = await loadFeed(env, logical, deps.cache, now);
    const shaped =
      resource === "history"
        ? shapeHistory(code, feed.doc, parseDays(new URL(request.url).searchParams.get("days")))
        : shapeForecast(code, feed.doc);
    if (shaped === null) return fail(503, "data_unavailable", quota);
    return json(200, { ...shaped, updatedAt: isoFromIssued(feed.issued), stale: isStale(feed.issued, now) }, quota);
  } catch (error) {
    if (error instanceof FeedNotFound) return fail(404, "unknown_code", quota);
    if (error instanceof FeedUnavailable) return fail(503, "data_unavailable", quota);
    throw error;
  }
}

export async function handle(request: Request, env: Env, deps: Deps): Promise<Response> {
  const segments = new URL(request.url).pathname.split("/").filter(Boolean);
  if (segments[0] !== "v1") return fail(404, "not_found");
  const rest = segments.slice(1);
  const path = rest.join("/");
  if (path === "checkout") return handleCheckout(request, env);
  if (path === "checkout/claim") return handleClaim(request, env);
  if (path === "stripe/webhook") return handleWebhook(request, env, deps);
  return handleData(request, env, deps, rest);
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const cache = (caches as unknown as { default: Deps["cache"] }).default;
    return handle(request, env, { now: Date.now, cache });
  },
};
