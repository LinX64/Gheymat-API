import { mail, messageMail } from "./template.js";

const TOKEN_URL = "https://oauth2.googleapis.com/token";
const SCOPE = "https://www.googleapis.com/auth/identitytoolkit";
const RESEND_URL = "https://api.resend.com/emails";
const FROM = "Gheymat AI <noreply@gheymatapp.com>";
const SUPPORT = "support@gheymatapp.com";
const EMAIL = /^(?=.{6,120}$)[^\s@<>"',;:\\()[\]]{1,64}@([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z0-9-]{2,63}$/;
const MAX_BODY = 8192;
const MAX_MESSAGE_BODY = 3_000_000;
const MAX_MESSAGE = 2000;
const MAX_PHOTOS = 3;
const MAX_PHOTO_BYTES = 700_000;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const LANG = /^[A-Za-z0-9_-]{1,8}$/;
const APP_VERSION = /^[A-Za-z0-9 ._()+-]{1,32}$/;
const KINDS = ["contact", "idea"];
const TOPICS = ["prices", "alerts", "pro", "account", "widgets", "app"];
const JSON_TYPE = /^application\/json\s*(;|$)/i;
const DAY_MS = 86_400_000;
const REPLY_FLOOR_MS = 1500;
const TIMEOUT_MS = 4000;
const DELIVERY_TIMEOUT_MS = { reset: 15_000, verify: 6000, code: 6000, message: 30_000 };
const CODE = /^\d{6}$/;
const KEYS_URL = "https://www.googleapis.com/service_accounts/v1/jwk/securetoken@system.gserviceaccount.com";
const KEYS_TTL_MS = 3_600_000;
const ALGORITHM = { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" };
const REQUEST_TYPES = { reset: "PASSWORD_RESET", verify: "VERIFY_EMAIL" };
const SITE = "https://gheymatapp.com";
const PREFLIGHT = { "access-control-allow-methods": "POST", "access-control-allow-headers": "content-type", "access-control-max-age": "86400" };
const UNKNOWN_ACCOUNT = ["EMAIL_NOT_FOUND", "USER_NOT_FOUND", "USER_DISABLED"];

let cached = null;
let cachedKeys = null;

export function resetTokenCache() {
  cached = null;
  cachedKeys = null;
}

function reply(status, body) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json", "cache-control": "no-store" },
  });
}

function b64url(input) {
  const bytes = typeof input === "string" ? new TextEncoder().encode(input) : input;
  return btoa(String.fromCharCode(...bytes)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

async function assertion(env, now) {
  const iat = Math.floor(now / 1000);
  const claims = { iss: env.FIREBASE_SA_EMAIL, scope: SCOPE, aud: TOKEN_URL, iat, exp: iat + 3600 };
  const input = `${b64url(JSON.stringify({ alg: "RS256", typ: "JWT" }))}.${b64url(JSON.stringify(claims))}`;
  const pem = env.FIREBASE_SA_KEY.replace(/\\n/g, "\n").replace(/-----[A-Z ]+-----/g, "").replace(/\s+/g, "");
  const der = Uint8Array.from(atob(pem), (c) => c.charCodeAt(0));
  const key = await crypto.subtle.importKey("pkcs8", der, ALGORITHM, false, ["sign"]);
  const signature = await crypto.subtle.sign(ALGORITHM.name, key, new TextEncoder().encode(input));
  return `${input}.${b64url(new Uint8Array(signature))}`;
}

async function accessToken(env, now) {
  if (cached && cached.expiresAt > now) return cached.token;
  const response = await fetch(TOKEN_URL, {
    method: "POST",
    headers: { "content-type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({
      grant_type: "urn:ietf:params:oauth:grant-type:jwt-bearer",
      assertion: await assertion(env, now),
    }).toString(),
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  if (!response.ok) throw new Error(`token_${response.status}`);
  const body = await response.json();
  cached = { token: body.access_token, expiresAt: now + (body.expires_in - 60) * 1000 };
  return cached.token;
}

export async function firebase(env, method, body) {
  const response = await fetch(`https://identitytoolkit.googleapis.com/v1/projects/${env.PROJECT_ID}/accounts:${method}`, {
    method: "POST",
    headers: { "content-type": "application/json", authorization: `Bearer ${await accessToken(env, Date.now())}` },
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  if (response.ok) return response.json();
  const failure = await response.json().catch(() => null);
  const code = String(failure?.error?.message ?? "").split(/[ :]/)[0];
  throw Object.assign(new Error(`firebase_${response.status}_${code}`), { code });
}

function decode(part) {
  return Uint8Array.from(atob(part.replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));
}

async function tokenKeys(now) {
  if (cachedKeys && cachedKeys.expiresAt > now) return cachedKeys.keys;
  const response = await fetch(KEYS_URL, { signal: AbortSignal.timeout(TIMEOUT_MS) });
  if (!response.ok) throw new Error(`keys_${response.status}`);
  const { keys } = await response.json();
  cachedKeys = { keys, expiresAt: now + KEYS_TTL_MS };
  return keys;
}

function parseToken(token) {
  try {
    const [header, payload, signature] = token.split(".");
    const text = (part) => JSON.parse(new TextDecoder().decode(decode(part)));
    return { header: text(header), claims: text(payload), signature: decode(signature), signed: `${header}.${payload}` };
  } catch {
    return null;
  }
}

async function tokenClaims(env, token, now) {
  const parsed = typeof token === "string" && token.length <= MAX_BODY ? parseToken(token) : null;
  if (parsed?.header.alg !== "RS256") return null;
  const { claims } = parsed;
  if (claims.aud !== env.PROJECT_ID || claims.iss !== `https://securetoken.google.com/${env.PROJECT_ID}` || !(claims.exp * 1000 > now)) return null;
  const jwk = (await tokenKeys(now)).find((key) => key.kid === parsed.header.kid);
  if (!jwk) return null;
  const key = await crypto.subtle.importKey("jwk", jwk, ALGORITHM, false, ["verify"]);
  const valid = await crypto.subtle.verify(ALGORITHM.name, key, parsed.signature, new TextEncoder().encode(parsed.signed));
  return valid ? claims : null;
}

async function resend(env, payload, timeout, headers) {
  const response = await fetch(RESEND_URL, {
    method: "POST",
    headers: { "content-type": "application/json", "user-agent": "gheymat-account-mail/1.0", authorization: `Bearer ${env.RESEND_API_KEY}`, ...headers },
    body: JSON.stringify({ from: FROM, ...payload }),
    signal: AbortSignal.timeout(timeout),
  });
  if (!response.ok) throw new Error(`resend_${response.status}`);
}

async function deliver(env, kind, email, value) {
  const { subject, html, text } = mail(kind, email, value);
  await resend(env, { to: [email], reply_to: SUPPORT, subject, html, text }, DELIVERY_TIMEOUT_MS[kind]);
}

async function digest(value) {
  const hash = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(value));
  return b64url(new Uint8Array(hash));
}

async function take(env, key, limit) {
  const stub = env.QUOTA.get(env.QUOTA.idFromName(await digest(key)));
  const response = await stub.fetch(`https://quota/?limit=${Number(limit)}`);
  return response.status === 200;
}

async function designed(env, kind, email, value) {
  if (!(await take(env, "all", env.DAILY_LIMIT))) throw new Error("daily_limit");
  await deliver(env, kind, email, value);
}

async function link(env, kind, email) {
  try {
    const { oobLink } = await firebase(env, "sendOobCode", { requestType: REQUEST_TYPES[kind], email, returnOobLink: true });
    return oobLink;
  } catch (error) {
    if (UNKNOWN_ACCOUNT.includes(error.code)) return null;
    throw error;
  }
}

async function deliverReset(env, email, oobLink, userIp) {
  try {
    await designed(env, "reset", email, oobLink);
  } catch (error) {
    console.error("designed_mail_failed", "reset", error.message);
    await firebase(env, "sendOobCode", { requestType: REQUEST_TYPES.reset, email, userIp }).catch((failure) => console.error("plain_mail_failed", failure.message));
  }
}

function mailbox(email) {
  const [name, domain] = email.split("@");
  const local = name.split("+")[0] || name;
  if (domain !== "gmail.com" && domain !== "googlemail.com") return `${local}@${domain}`;
  return `${local.replaceAll(".", "")}@gmail.com`;
}

export async function sendCode(env, email, code) {
  const address = typeof email === "string" ? email.trim().toLowerCase() : "";
  if (!env.RESEND_API_KEY || !EMAIL.test(address) || !CODE.test(code)) return { ok: false };
  try {
    if (!(await take(env, `code:${mailbox(address)}`, env.ADDRESS_LIMIT))) return { ok: false };
    await designed(env, "code", address, code);
    return { ok: true };
  } catch (error) {
    console.error("code_mail_failed", error.message);
    return { ok: false };
  }
}

async function reset({ env, input, ctx, ip }) {
  const email = typeof input.email === "string" ? input.email.trim().toLowerCase() : "";
  if (!EMAIL.test(email)) return reply(400, { error: "email_invalid" });
  if (!(await take(env, `address:${mailbox(email)}`, env.ADDRESS_LIMIT))) return reply(429, { error: "rate_limited" });
  const [oobLink] = await Promise.all([link(env, "reset", email), new Promise((done) => setTimeout(done, REPLY_FLOOR_MS))]);
  if (oobLink) ctx.waitUntil(deliverReset(env, email, oobLink, ip));
  return reply(200, { ok: true });
}

async function verify({ env, input }) {
  const claims = await tokenClaims(env, input.idToken, Date.now());
  if (!claims?.email) return reply(401, { error: "token_invalid" });
  if (claims.email_verified) return reply(200, { ok: true });
  const email = claims.email.toLowerCase();
  if (!(await take(env, `address:${mailbox(email)}`, env.ADDRESS_LIMIT))) return reply(429, { error: "rate_limited" });
  const oobLink = await link(env, "verify", email);
  if (oobLink) await designed(env, "verify", email, oobLink);
  return reply(200, { ok: true });
}

const matches = (value, pattern) => typeof value === "string" && pattern.test(value);

function isMessage(value) {
  const text = typeof value === "string" ? value.trim() : "";
  return text.length > 0 && text.length <= MAX_MESSAGE * 2 && [...text].length <= MAX_MESSAGE;
}

function isPhoto(data) {
  if (typeof data !== "string" || !data.startsWith("/9j/") || data.length % 4 !== 0) return false;
  const padding = data.endsWith("==") ? 2 : Number(data.endsWith("="));
  const size = (data.length / 4) * 3 - padding;
  if (size > MAX_PHOTO_BYTES) return false;
  try {
    return atob(data).length === size;
  } catch {
    return false;
  }
}

function fieldError({ id, kind, topic, message, lang, appVersion, images }) {
  if (!matches(id, UUID)) return "id_invalid";
  if (!KINDS.includes(kind)) return "kind_invalid";
  if (topic !== undefined && !TOPICS.includes(topic)) return "topic_invalid";
  if (!isMessage(message)) return "message_invalid";
  if (!matches(lang, LANG)) return "lang_invalid";
  if (!matches(appVersion, APP_VERSION)) return "app_version_invalid";
  if (!Array.isArray(images) || images.length < 1 || images.length > MAX_PHOTOS || !images.every(isPhoto)) return "images_invalid";
  return null;
}

async function sendMessage({ env, input }) {
  const claims = await tokenClaims(env, input.idToken, Date.now());
  if (!claims?.email || !claims.sub) return reply(401, { error: "token_invalid" });
  const error = fieldError(input);
  if (error) return reply(400, { error });
  const allowed = (await take(env, `message:${claims.sub}`, env.MESSAGE_ACCOUNT_LIMIT)) && (await take(env, "messages", env.MESSAGE_DAILY_LIMIT));
  if (!allowed) return reply(429, { error: "rate_limited" });
  const { id, kind, topic, message, lang, appVersion, images } = input;
  const content = messageMail({ kind, topic, message: message.trim(), lang, appVersion, email: claims.email, confirmed: claims.email_verified === true });
  const attachments = images.map((data, index) => ({ filename: `photo-${index + 1}.jpg`, content: data }));
  const key = await digest(`${claims.sub}:${id.toLowerCase()}`);
  await resend(env, { to: [SUPPORT], reply_to: claims.email, ...content, attachments }, DELIVERY_TIMEOUT_MS.message, { "idempotency-key": key });
  return reply(200, { ok: true });
}

export function visitor(ip) {
  if (!ip) return "unknown";
  if (!ip.includes(":") || ip.includes(".")) return ip;
  const [head, tail] = ip.toLowerCase().split("::");
  const left = head ? head.split(":") : [];
  const right = tail ? tail.split(":") : [];
  const groups = tail === undefined ? left : [...left, ...Array(Math.max(0, 8 - left.length - right.length)).fill("0"), ...right];
  return groups.slice(0, 4).map((g) => g.replace(/^0+(?=.)/, "")).join(":");
}

const ROUTES = { "/v1/account/reset": reset, "/v1/account/verify": verify, "/v1/account/message": sendMessage };

function readJson(text, limit) {
  if (text.length > limit) return null;
  try {
    const value = JSON.parse(text);
    return value && typeof value === "object" ? value : null;
  } catch {
    return null;
  }
}

export class Quota {
  constructor(ctx) {
    this.storage = ctx.storage;
  }

  async fetch(request) {
    const limit = Number(new URL(request.url).searchParams.get("limit"));
    const used = (await this.storage.get("used")) ?? 0;
    if (used >= limit) return new Response(null, { status: 429 });
    if (used === 0) await this.storage.setAlarm(Date.now() + DAY_MS);
    await this.storage.put("used", used + 1);
    return new Response(null, { status: 200 });
  }

  async alarm() {
    await this.storage.deleteAll();
  }
}

async function answer(request, env, ctx) {
  const route = ROUTES[new URL(request.url).pathname];
  if (!route) return reply(404, { error: "not_found" });
  if (request.method !== "POST") return reply(405, { error: "method_not_allowed" });
  if (!JSON_TYPE.test(request.headers.get("content-type") ?? "")) return reply(415, { error: "unsupported_type" });
  if (!env.RESEND_API_KEY || !env.FIREBASE_SA_EMAIL || !env.FIREBASE_SA_KEY) return reply(503, { error: "not_configured" });
  const large = route === sendMessage;
  const limit = large ? MAX_MESSAGE_BODY : MAX_BODY;
  if (Number(request.headers.get("content-length") ?? 0) > limit) return reply(413, { error: "too_large" });
  const ip = request.headers.get("cf-connecting-ip") ?? undefined;
  const admitted = () => take(env, `visitor:${visitor(ip)}`, env.VISITOR_LIMIT);
  try {
    if (large && !(await admitted())) return reply(429, { error: "rate_limited" });
    const text = await request.text();
    if (large && text.length > limit) return reply(413, { error: "too_large" });
    const input = readJson(text, limit);
    if (!input) return reply(400, { error: "bad_json" });
    if (!large && !(await admitted())) return reply(429, { error: "rate_limited" });
    return await route({ env, input, ctx, ip });
  } catch (error) {
    console.error("request_failed", error.message);
    return reply(502, { error: "send_failed" });
  }
}

export default {
  async fetch(request, env, ctx) {
    const fromSite = request.headers.get("origin") === SITE;
    const preflight = fromSite && request.method === "OPTIONS" && new URL(request.url).pathname in ROUTES;
    const response = preflight ? new Response(null, { status: 204, headers: PREFLIGHT }) : await answer(request, env, ctx);
    response.headers.set("vary", "Origin");
    if (fromSite) response.headers.set("access-control-allow-origin", SITE);
    return response;
  },
};
