import { owner } from "./access.js";
import { Ledger, UNLOCK_MS } from "./ledger.js";
import { matchingStep } from "./totp.js";

export { Ledger };

const MAX_BODY = 4096;
const MAX_NOTE = 80;
const COOKIE = "__Host-unlock";
const NEEDED = ["TEAM_DOMAIN", "ACCESS_AUD", "ADMIN_EMAIL", "TOTP_SECRET"];
const HEADERS = {
  "content-security-policy":
    "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self' data:; connect-src 'self'; form-action 'none'; base-uri 'none'; frame-ancestors 'none'",
  "cache-control": "no-store",
  "referrer-policy": "no-referrer",
  "x-content-type-options": "nosniff",
  "x-frame-options": "DENY",
  "cross-origin-opener-policy": "same-origin",
  "cross-origin-resource-policy": "same-origin",
  "strict-transport-security": "max-age=31536000",
  "x-robots-tag": "noindex, nofollow",
};

function reply(status, body, extra = {}) {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json", ...extra } });
}

async function ledger(env, op, input = {}) {
  const stub = env.LEDGER.get(env.LEDGER.idFromName("main"));
  const response = await stub.fetch("https://ledger/", { method: "POST", body: JSON.stringify({ op, ...input }) });
  if (!response.ok) throw new Error("ledger_failed");
  return response.json();
}

async function digest(value) {
  const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(value)));
  return [...hash].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}

async function unlockedUntil(request, env, who, now) {
  const cookie = (request.headers.get("cookie") ?? "").split(/;\s*/).find((part) => part.startsWith(`${COOKIE}=`));
  if (!cookie) return null;
  return (await ledger(env, "unlocked", { who, token: await digest(cookie.slice(COOKIE.length + 1)), now })).until;
}

async function customers({ env, request, who, now }) {
  const [{ customers: list, truncated }, until] = await Promise.all([env.API.list(), unlockedUntil(request, env, who, now)]);
  const uids = list.map((one) => one.uid).filter(Boolean);
  const people = uids.length > 0 ? await env.USERS.byId(uids).catch(() => null) : {};
  const named = list.map((one) => ({ ...one, email: people?.[one.uid]?.email ?? one.email, joined: people?.[one.uid]?.joined ?? one.created }));
  return reply(200, { customers: named, truncated, namesMissing: people === null, unlockedUntil: until, now });
}

async function unlock({ env, input, who, now }) {
  const step = await matchingStep(env.TOTP_SECRET, input.code, now);
  const secret = [...crypto.getRandomValues(new Uint8Array(32))].map((byte) => byte.toString(16).padStart(2, "0")).join("");
  const result = await ledger(env, "unlock", { step, who, token: await digest(secret), now });
  if (!result.ok) return reply(result.error === "locked" ? 429 : 403, { error: result.error, until: result.until });
  const cookie = `${COOKIE}=${secret}; Path=/; Max-Age=${UNLOCK_MS / 1000}; Secure; HttpOnly; SameSite=Strict`;
  return reply(200, { unlockedUntil: result.until }, { "set-cookie": cookie });
}

async function recorded(env, now, { action, ...entry }, work, forget) {
  const { type, plan, until, limit, ips } = action;
  const kept = { type: String(type).slice(0, 20), plan, until, limit, addresses: Array.isArray(ips) ? ips.length : undefined };
  const { key } = await ledger(env, "start", { entry: { ...entry, action: kept }, now });
  let result;
  try {
    result = await work();
  } catch {
    result = { ok: false, status: 502, error: "failed" };
  }
  await ledger(env, "finish", { key, error: result.ok ? undefined : result.error, forget });
  return result.ok ? reply(200, { ok: true }) : reply(result.status, { error: result.error });
}

const note = (input) => (typeof input.why === "string" ? input.why.slice(0, MAX_NOTE) : "");

async function change({ env, input, now }) {
  const { id, action } = input;
  if (typeof id !== "string" || id.length > 128 || typeof action?.type !== "string") return reply(400, { error: "bad_request" });
  const waiting = id.startsWith("grant_");
  const typed = typeof input.email === "string" ? input.email.slice(0, 254) : "";
  const people = waiting || id.startsWith("sub_") ? {} : await env.USERS.byId([id]).catch(() => null);
  if (people === null && action.type === "delete") return reply(502, { error: "no_email" });
  const person = people?.[id];
  const email = person?.email ?? typed;
  if (action.type === "delete" && String(input.confirm ?? "").trim().toLowerCase() !== email.toLowerCase()) return reply(400, { error: "wrong_email" });
  if (waiting && action.type !== "endFree") return reply(409, { error: "no_key" });
  const work = () => (waiting ? env.API.cancelByEmail(email) : env.API.change(id, action));
  return recorded(env, now, { id, email, action, why: note(input) }, work, action.type === "delete" ? { id, email } : undefined);
}

async function give({ env, input, now }) {
  const { plan, until } = input;
  const email = typeof input.email === "string" ? input.email.trim() : "";
  if (!email || email.length > 254) return reply(400, { error: "bad_request" });
  const uid = await env.USERS.confirmed(email).catch(() => undefined);
  if (uid === undefined) return reply(502, { error: "no_email" });
  const action = { type: "free", plan, until };
  const work = () => (uid ? env.API.change(uid, action) : env.API.giveByEmail(email, plan, until));
  return recorded(env, now, { id: uid ?? "", email, action, why: note(input) }, work);
}

const READS = { "/api/customers": customers, "/api/history": async ({ env }) => reply(200, await ledger(env, "history")) };
const WRITES = { "/api/unlock": unlock, "/api/change": change, "/api/give": give };

async function body(request) {
  const text = await request.text();
  if (text.length > MAX_BODY) return null;
  try {
    const value = JSON.parse(text);
    return value && typeof value === "object" && !Array.isArray(value) ? value : null;
  } catch {
    return null;
  }
}

async function write(context, path) {
  const { request, env, who, now } = context;
  if (request.headers.get("origin") !== new URL(request.url).origin) return reply(403, { error: "forbidden_origin" });
  if (!/^application\/json\s*(;|$)/i.test(request.headers.get("content-type") ?? "")) return reply(415, { error: "unsupported_type" });
  if (path !== "/api/unlock" && (await unlockedUntil(request, env, who, now)) === null) return reply(403, { error: "code_needed" });
  const input = await body(request);
  return input === null ? reply(400, { error: "bad_request" }) : WRITES[path]({ ...context, input });
}

async function route(request, env, now) {
  if (NEEDED.some((key) => !env[key])) return reply(503, { error: "not_configured" });
  const who = await owner(request, env, now);
  if (who === null) return reply(403, { error: "forbidden" });
  const { pathname } = new URL(request.url);
  const context = { request, env, who, now };
  if (request.method === "GET" && Object.hasOwn(READS, pathname)) return READS[pathname](context);
  if (request.method === "POST" && Object.hasOwn(WRITES, pathname)) return write(context, pathname);
  if (pathname.startsWith("/api/") || request.method !== "GET") return reply(404, { error: "not_found" });
  return env.ASSETS.fetch(request);
}

export default {
  async fetch(request, env) {
    let response;
    try {
      response = await route(request, env, Date.now());
    } catch (error) {
      console.error("request_failed", error instanceof Error ? error.name : "unknown");
      response = reply(502, { error: "failed" });
    }
    const safe = new Response(response.body, response);
    for (const [key, value] of Object.entries(HEADERS)) safe.headers.set(key, value);
    return safe;
  },
};
