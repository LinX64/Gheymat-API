import { mail } from "./template.js";

const TOKEN_URL = "https://oauth2.googleapis.com/token";
const SCOPE = "https://www.googleapis.com/auth/identitytoolkit";
const RESEND_URL = "https://api.resend.com/emails";
const FROM = "Gheymat AI <noreply@gheymatapp.com>";
const REPLY_TO = "support@gheymatapp.com";
const EMAIL = /^(?=.{6,120}$)[^\s@<>"',;:\\()[\]]{1,64}@([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z0-9-]{2,63}$/;
const MAX_BODY = 8192;
const DAY_MS = 86_400_000;
const REPLY_FLOOR_MS = 1500;
const TIMEOUT_MS = 4000;
const REQUEST_TYPES = { reset: "PASSWORD_RESET", verify: "VERIFY_EMAIL" };
const UNKNOWN_ACCOUNT = ["EMAIL_NOT_FOUND", "USER_NOT_FOUND", "USER_DISABLED"];

let cached = null;

export function resetTokenCache() {
  cached = null;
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
  const algorithm = { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" };
  const key = await crypto.subtle.importKey("pkcs8", der, algorithm, false, ["sign"]);
  const signature = await crypto.subtle.sign(algorithm.name, key, new TextEncoder().encode(input));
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

async function firebase(env, method, body) {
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

async function deliver(env, kind, email, link) {
  const { subject, html, text } = mail(kind, email, link);
  const response = await fetch(RESEND_URL, {
    method: "POST",
    headers: { "content-type": "application/json", authorization: `Bearer ${env.RESEND_API_KEY}` },
    body: JSON.stringify({ from: FROM, to: [email], reply_to: REPLY_TO, subject, html, text }),
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  if (!response.ok) throw new Error(`resend_${response.status}`);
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

async function send(env, kind, email, plain) {
  const request = { requestType: REQUEST_TYPES[kind], email };
  try {
    if (!(await take(env, "all", env.DAILY_LIMIT))) throw new Error("daily_limit");
    const { oobLink } = await firebase(env, "sendOobCode", { ...request, returnOobLink: true });
    await deliver(env, kind, email, oobLink);
  } catch (error) {
    if (UNKNOWN_ACCOUNT.includes(error.code)) return;
    console.error("designed_mail_failed", kind, error.message);
    await firebase(env, "sendOobCode", { ...request, ...plain });
  }
}

async function reset(env, input) {
  const email = typeof input.email === "string" ? input.email.trim().toLowerCase() : "";
  if (!EMAIL.test(email)) return reply(400, { error: "email_invalid" });
  if (!(await take(env, `address:${email}`, env.ADDRESS_LIMIT))) return reply(429, { error: "rate_limited" });
  const floor = new Promise((done) => setTimeout(done, REPLY_FLOOR_MS));
  try {
    await send(env, "reset", email, {});
  } catch (error) {
    if (!UNKNOWN_ACCOUNT.includes(error.code)) throw error;
  } finally {
    await floor;
  }
  return reply(200, { ok: true });
}

async function verify(env, input) {
  if (typeof input.idToken !== "string" || !input.idToken) return reply(400, { error: "token_missing" });
  const { idToken } = input;
  const account = await firebase(env, "lookup", { idToken }).catch((error) => {
    if (error.code) return null;
    throw error;
  });
  const user = account?.users?.[0];
  if (!user?.email) return reply(401, { error: "token_invalid" });
  if (user.emailVerified) return reply(200, { ok: true });
  if (!(await take(env, `address:${user.email.toLowerCase()}`, env.ADDRESS_LIMIT))) return reply(429, { error: "rate_limited" });
  await send(env, "verify", user.email, { idToken });
  return reply(200, { ok: true });
}

const ROUTES = { "/v1/account/reset": reset, "/v1/account/verify": verify };

async function readJson(request) {
  const text = await request.text();
  if (text.length > MAX_BODY) return null;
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

export default {
  async fetch(request, env) {
    const route = ROUTES[new URL(request.url).pathname];
    if (!route) return reply(404, { error: "not_found" });
    if (request.method !== "POST") return reply(405, { error: "method_not_allowed" });
    if (!env.RESEND_API_KEY || !env.FIREBASE_SA_EMAIL || !env.FIREBASE_SA_KEY) return reply(503, { error: "not_configured" });
    if (Number(request.headers.get("content-length") ?? 0) > MAX_BODY) return reply(413, { error: "too_large" });
    const input = await readJson(request);
    if (!input) return reply(400, { error: "bad_json" });
    try {
      const visitor = request.headers.get("cf-connecting-ip") ?? "unknown";
      if (!(await take(env, `visitor:${visitor}`, env.VISITOR_LIMIT))) return reply(429, { error: "rate_limited" });
      return await route(env, input);
    } catch (error) {
      console.error("request_failed", error.message);
      return reply(502, { error: "send_failed" });
    }
  },
};
