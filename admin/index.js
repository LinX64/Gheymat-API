import { owner } from "./access.js";
import { Ledger, SIGNED_MS, UNLOCK_MS } from "./ledger.js";
import { matchingStep } from "./totp.js";

export { Ledger };

const MAX_BODY = 4096;
const MAX_NOTE = 80;
const MAX_NAME = 60;
const UNLOCK = "__Host-unlock";
const SESSION = "__Host-session";
const NONCE = "__Host-nonce";
const NONCE_S = 600;
const NEEDED = ["GOOGLE_CLIENT_ID", "ADMIN_EMAIL", "TOTP_SECRET"];
const GOOGLE = "https://accounts.google.com/o/oauth2/v2/auth";
const OPEN = new Set(["/signin", "/signin.js", "/styles.css", "/api.css", "/admin.css", "/img/icon-96.png", "/fonts/lexend-latin.woff2", "/fonts/lexend-latin-ext.woff2"]);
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

function reply(status, body, cookies = []) {
  const headers = new Headers({ "content-type": "application/json" });
  for (const cookie of cookies) headers.append("set-cookie", cookie);
  return new Response(JSON.stringify(body), { status, headers });
}

const setCookie = (name, value, seconds, site = "Strict") => `${name}=${value}; Path=/; Max-Age=${seconds}; Secure; HttpOnly; SameSite=${site}`;

function readCookie(request, name, length = 64) {
  const part = (request.headers.get("cookie") ?? "").split(/;\s*/).find((one) => one.startsWith(`${name}=`));
  const value = part?.slice(name.length + 1) ?? "";
  return value.length === length && /^[a-f0-9]+$/.test(value) ? value : null;
}

const hex = (bytes) => [...bytes].map((byte) => byte.toString(16).padStart(2, "0")).join("");
const random = () => hex(crypto.getRandomValues(new Uint8Array(32)));

async function ledger(env, op, input = {}) {
  const stub = env.LEDGER.get(env.LEDGER.idFromName("main"));
  const response = await stub.fetch("https://ledger/", { method: "POST", body: JSON.stringify({ op, ...input }) });
  if (!response.ok) throw new Error("ledger_failed");
  return response.json();
}

async function digest(value) {
  return hex(new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(value))));
}

const settings = (env) => digest(NEEDED.map((key) => env[key]).join("\n"));
const sealed = async (value, print) => value + (await digest(`${value}\n${print}`));

async function signedIn(request, env, now) {
  const cookie = readCookie(request, SESSION, 128);
  if (cookie === null) return null;
  const print = await settings(env);
  if (cookie !== (await sealed(cookie.slice(0, 64), print))) return null;
  return (await ledger(env, "signed", { token: await digest(cookie), print, now })).who;
}

async function start(request, env) {
  const nonce = random();
  const query = new URLSearchParams({
    client_id: env.GOOGLE_CLIENT_ID,
    redirect_uri: `${new URL(request.url).origin}/signin`,
    response_type: "id_token",
    scope: "openid email",
    prompt: "select_account",
    nonce: await digest(nonce),
  });
  return new Response(null, { status: 302, headers: { location: `${GOOGLE}?${query}`, "set-cookie": setCookie(NONCE, nonce, NONCE_S) } });
}

async function signIn({ request, env, input, now }) {
  const nonce = readCookie(request, NONCE);
  if (nonce === null) return reply(403, { error: "start_again" });
  const who = await owner(input.credential, env, await digest(nonce), now);
  if (who === null) return reply(403, { error: "wrong_account" });
  const print = await settings(env);
  const session = await sealed(random(), print);
  const secret = random();
  const step = await matchingStep(env.TOTP_SECRET, input.code, now);
  const result = await ledger(env, "unlock", { step, who, token: await digest(secret), now, print, signin: await digest(session) });
  if (!result.ok) return reply(result.error === "locked" ? 429 : 403, { error: result.error, until: result.until });
  return reply(200, { ok: true }, [setCookie(SESSION, session, SIGNED_MS / 1000, "Lax"), setCookie(UNLOCK, secret, UNLOCK_MS / 1000), setCookie(NONCE, "", 0)]);
}

async function signOut({ env }) {
  await ledger(env, "signout");
  return reply(200, { ok: true }, [setCookie(SESSION, "", 0, "Lax"), setCookie(UNLOCK, "", 0)]);
}

async function unlockedUntil(request, env, who, now) {
  const cookie = readCookie(request, UNLOCK);
  if (cookie === null) return null;
  return (await ledger(env, "unlocked", { who, token: await digest(cookie), now })).until;
}

const nameKey = (id, email) => (email || id).toLowerCase();

async function customers({ env, request, who, now }) {
  const [{ customers: list, truncated }, until] = await Promise.all([env.API.list(), unlockedUntil(request, env, who, now)]);
  const uids = list.map((one) => one.uid).filter(Boolean);
  const people = uids.length > 0 ? await env.USERS.byId(uids).catch(() => null) : {};
  const named = list.map((one) => ({ ...one, email: people?.[one.uid]?.email ?? one.email, joined: people?.[one.uid]?.joined ?? one.created }));
  const keys = named.map((one) => nameKey(one.id, one.email));
  const { names } = await ledger(env, "names", { keys, complete: !truncated && people !== null, now });
  named.forEach((one, i) => {
    one.name = people === null && one.uid ? null : (names[keys[i]] ?? null);
  });
  return reply(200, { customers: named, truncated, namesMissing: people === null, unlockedUntil: until, now });
}

async function unlock({ env, input, who, now }) {
  const step = await matchingStep(env.TOTP_SECRET, input.code, now);
  const secret = random();
  const result = await ledger(env, "unlock", { step, who, token: await digest(secret), now, print: await settings(env) });
  if (!result.ok) return reply(result.error === "locked" ? 429 : 403, { error: result.error, until: result.until });
  return reply(200, { unlockedUntil: result.until }, [setCookie(UNLOCK, secret, UNLOCK_MS / 1000)]);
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
  return result.ok ? reply(200, { ok: true }) : reply(result.status, { error: result.error, email: result.email });
}

const note = (input) => (typeof input.why === "string" ? input.why.slice(0, MAX_NOTE) : "");
const nameOf = (input) => (typeof input.name === "string" ? input.name.trim().slice(0, MAX_NAME) : "");

async function twoStepOff({ env, input, now }) {
  const { id, action } = input;
  const typed = typeof input.confirm === "string" ? input.confirm.trim() : "";
  if (!typed || typed.length > 254) return reply(400, { error: "bad_request" });
  if (/^(grant|sub)_/.test(id)) return reply(409, { error: "no_account" });
  const searched = typeof input.email === "string" ? input.email.trim().slice(0, 254) : "";
  const uid = id || (await env.USERS.confirmed(searched).catch(() => undefined));
  if (uid === undefined) return reply(502, { error: "no_email" });
  if (!uid) return reply(404, { error: "no_account" });
  const people = await env.USERS.byId([uid]).catch(() => null);
  const email = people?.[uid]?.email ?? (searched || typed);
  return recorded(env, now, { id: uid, email, action, why: note(input) }, () => env.API.twoStepOff(uid, typed));
}

async function change({ env, input, now }) {
  const { id, action } = input;
  if (typeof id !== "string" || id.length > 128 || typeof action?.type !== "string") return reply(400, { error: "bad_request" });
  if (action.type === "twoStepOff") return twoStepOff({ env, input, now });
  const waiting = id.startsWith("grant_");
  const typed = typeof input.email === "string" ? input.email.slice(0, 254) : "";
  const people = waiting || id.startsWith("sub_") ? {} : await env.USERS.byId([id]).catch(() => null);
  if (people === null && ["name", "delete"].includes(action.type)) return reply(502, { error: "no_email" });
  const person = people?.[id];
  const email = person?.email ?? typed;
  if (action.type === "delete" && String(input.confirm ?? "").trim().toLowerCase() !== email.toLowerCase()) return reply(400, { error: "wrong_email" });
  if (action.type === "name") {
    const rename = () => ledger(env, "rename", { who: nameKey(id, email), name: nameOf(action), now });
    return recorded(env, now, { id, email, action, why: "" }, rename);
  }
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
  const work = async () => {
    const result = await (uid ? env.API.change(uid, action) : env.API.giveByEmail(email, plan, until));
    if (result.ok && nameOf(input)) await ledger(env, "rename", { who: nameKey("", email), name: nameOf(input), now }).catch(() => null);
    return result;
  };
  return recorded(env, now, { id: uid ?? "", email, action, why: note(input) }, work);
}

const READS = { "/api/customers": customers, "/api/history": async ({ env }) => reply(200, await ledger(env, "history")) };
const WRITES = { "/api/session": signIn, "/api/signout": signOut, "/api/unlock": unlock, "/api/change": change, "/api/give": give };
const CODED = new Set(["/api/change", "/api/give"]);

async function readText(request) {
  const parts = [];
  let size = 0;
  for await (const part of request.body ?? []) {
    size += part.length;
    if (size > MAX_BODY) return null;
    parts.push(part);
  }
  return new Blob(parts).text();
}

async function body(request) {
  const text = await readText(request);
  if (text === null) return null;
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
  if (CODED.has(path) && (await unlockedUntil(request, env, who, now)) === null) return reply(403, { error: "code_needed" });
  const input = await body(request);
  return input === null ? reply(400, { error: "bad_request" }) : WRITES[path]({ ...context, input });
}

async function route(request, env, now) {
  if (NEEDED.some((key) => !env[key])) return reply(503, { error: "not_configured" });
  const { pathname } = new URL(request.url);
  const reading = request.method === "GET";
  if (reading && OPEN.has(pathname)) return env.ASSETS.fetch(request);
  if (reading && pathname === "/signin/start") return start(request, env);
  if (request.method === "POST" && pathname === "/api/session") return write({ request, env, now }, pathname);
  const who = await signedIn(request, env, now);
  if (who === null) return reading && pathname === "/" ? new Response(null, { status: 302, headers: { location: "/signin" } }) : reply(401, { error: "signed_out" });
  const context = { request, env, who, now };
  if (reading && Object.hasOwn(READS, pathname)) return READS[pathname](context);
  if (request.method === "POST" && Object.hasOwn(WRITES, pathname)) return write(context, pathname);
  if (pathname.startsWith("/api/") || !reading) return reply(404, { error: "not_found" });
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
