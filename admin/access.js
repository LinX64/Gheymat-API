const RSA = { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" };
const KEYS_TTL_MS = 3_600_000;
const REFETCH_MS = 60_000;
const TIMEOUT_MS = 5000;
const MAX_TOKEN = 3500;
const FRESH_S = 600;
const KEYS_URL = "https://www.googleapis.com/oauth2/v3/certs";
const ISSUERS = ["https://accounts.google.com", "accounts.google.com"];

let cached = { keys: [], at: Number.NEGATIVE_INFINITY };

export function resetKeys() {
  cached = { keys: [], at: Number.NEGATIVE_INFINITY };
}

function bytes(part) {
  return Uint8Array.from(atob(part.replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));
}

function parse(token) {
  try {
    const [header, claims, signature, ...rest] = token.split(".");
    if (rest.length > 0) return null;
    const read = (part) => JSON.parse(new TextDecoder().decode(bytes(part)));
    return { header: read(header), claims: read(claims), signature: bytes(signature), signed: `${header}.${claims}` };
  } catch {
    return null;
  }
}

async function publicKey(kid, now) {
  const known = cached.keys.find((key) => key.kid === kid);
  const age = now - cached.at;
  if (known && age < KEYS_TTL_MS) return known;
  if (!known && age < REFETCH_MS) return null;
  const response = await fetch(KEYS_URL, { signal: AbortSignal.timeout(TIMEOUT_MS) });
  if (!response.ok) throw new Error("google_keys_unavailable");
  cached = { keys: (await response.json()).keys ?? [], at: now };
  return cached.keys.find((key) => key.kid === kid) ?? null;
}

export async function owner(credential, env, nonce, now) {
  if (typeof credential !== "string" || credential.length > MAX_TOKEN) return null;
  const parsed = parse(credential);
  if (parsed === null || parsed.header?.alg !== "RS256" || typeof parsed.header.kid !== "string") return null;
  const claims = parsed.claims ?? {};
  const seconds = now / 1000;
  if (!ISSUERS.includes(claims.iss) || claims.aud !== env.GOOGLE_CLIENT_ID || (claims.azp ?? claims.aud) !== claims.aud || claims.nonce !== nonce) return null;
  if (!(claims.exp > seconds) || !(claims.iat > seconds - FRESH_S) || claims.iat > seconds + 60) return null;
  if (claims.email_verified !== true || typeof claims.email !== "string") return null;
  if (claims.email.toLowerCase() !== env.ADMIN_EMAIL.trim().toLowerCase()) return null;
  const jwk = await publicKey(parsed.header.kid, now);
  if (jwk === null) return null;
  const key = await crypto.subtle.importKey("jwk", { kty: "RSA", n: jwk.n, e: jwk.e, alg: "RS256", ext: true }, RSA, false, ["verify"]);
  const valid = await crypto.subtle.verify(RSA.name, key, parsed.signature, new TextEncoder().encode(parsed.signed));
  return valid && typeof claims.sub === "string" && claims.sub ? claims.sub : null;
}
