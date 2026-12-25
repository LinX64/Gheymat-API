import { decodeBase64 } from "./b64";

const KEYS_URL = "https://www.googleapis.com/service_accounts/v1/jwk/securetoken@system.gserviceaccount.com";
const KEY_REFRESH_COOLDOWN_MS = 60_000;
const DEFAULT_MAX_AGE_MS = 300_000;
const KEY_TIMEOUT_MS = 5_000;
const MAX_KEY_AGE_MS = 86_400_000;
const MAX_TOKEN_CHARS = 8192;
const MAX_CLOCK_SKEW_S = 60;
const MAX_UID_CHARS = 128;
const RSA = { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" } as const;

export interface VerifiedUser {
  uid: string;
  email: string;
  emailVerified: boolean;
  authTime: number;
}

export class KeyUnavailable extends Error {}

export class GoogleKeys {
  private keys = new Map<string, CryptoKey>();
  private expiresAt = 0;
  private lastAttempt = Number.NEGATIVE_INFINITY;
  private fetchedAt = Number.NEGATIVE_INFINITY;
  private failed = false;
  private pending: Promise<void> | null = null;
  private startedAt = Number.NEGATIVE_INFINITY;
  private readonly timeoutMs: number;
  private readonly fetcher: typeof fetch;
  private readonly url: string;

  constructor(fetcher: typeof fetch = (input, init) => fetch(input, init), url: string = KEYS_URL, timeoutMs: number = KEY_TIMEOUT_MS) {
    this.timeoutMs = timeoutMs;
    this.fetcher = fetcher;
    this.url = url;
  }

  async key(kid: string, now: number): Promise<CryptoKey | null> {
    const usable = now - this.fetchedAt < MAX_KEY_AGE_MS;
    const wanted = !usable || now >= this.expiresAt || !this.keys.has(kid);
    if (wanted && (this.pending !== null || !usable || now - this.lastAttempt >= KEY_REFRESH_COOLDOWN_MS)) await this.sharedRefresh(now);
    if (now - this.fetchedAt >= MAX_KEY_AGE_MS) throw new KeyUnavailable("old");
    const found = this.keys.get(kid);
    if (found) return found;
    if (this.failed) throw new KeyUnavailable("refresh");
    return null;
  }

  private async sharedRefresh(now: number): Promise<void> {
    if (this.pending === null || now - this.startedAt >= this.timeoutMs) this.startRefresh(now);
    let timer: ReturnType<typeof setTimeout> | undefined;
    const givenUp = new Promise<void>((resolve) => {
      timer = setTimeout(() => {
        this.failed = true;
        resolve();
      }, this.timeoutMs);
    });
    await Promise.race([this.pending, givenUp]);
    clearTimeout(timer ?? null);
  }

  private startRefresh(now: number): void {
    this.startedAt = now;
    const run: Promise<void> = this.refresh(now)
      .then(
        () => {
          this.failed = false;
        },
        () => {
          this.failed = true;
        },
      )
      .finally(() => {
        if (this.pending === run) this.pending = null;
      });
    this.pending = run;
  }

  private async refresh(now: number): Promise<void> {
    this.lastAttempt = now;
    let response: Response;
    try {
      response = await this.fetcher(this.url, { signal: AbortSignal.timeout(this.timeoutMs) });
    } catch {
      throw new KeyUnavailable("fetch");
    }
    if (!response.ok) throw new KeyUnavailable("status");
    const body = (await response.json().catch(() => null)) as { keys?: unknown } | null;
    if (!Array.isArray(body?.keys)) throw new KeyUnavailable("shape");
    const next = new Map<string, CryptoKey>();
    for (const entry of body.keys as Record<string, unknown>[]) {
      if (typeof entry.kid !== "string" || entry.kty !== "RSA") continue;
      const jwk = { kty: "RSA", n: entry.n as string, e: entry.e as string, alg: "RS256", ext: true } satisfies JsonWebKey;
      next.set(entry.kid, await crypto.subtle.importKey("jwk", jwk, RSA, false, ["verify"]));
    }
    const maxAge = /max-age=(\d+)/.exec(response.headers.get("cache-control") ?? "");
    this.expiresAt = now + (maxAge ? Number(maxAge[1]) * 1000 : DEFAULT_MAX_AGE_MS);
    this.keys = next;
    this.fetchedAt = now;
  }
}

export const googleKeys = new GoogleKeys();

function parseJson(part: string): Record<string, unknown> | null {
  const bytes = base64UrlBytes(part);
  if (bytes === null) return null;
  try {
    const value: unknown = JSON.parse(new TextDecoder().decode(bytes));
    return typeof value === "object" && value !== null && !Array.isArray(value) ? (value as Record<string, unknown>) : null;
  } catch {
    return null;
  }
}

function base64UrlBytes(part: string): Uint8Array | null {
  if (!/^[A-Za-z0-9_-]+$/.test(part)) return null;
  const padded = part.replace(/-/g, "+").replace(/_/g, "/").padEnd(Math.ceil(part.length / 4) * 4, "=");
  try {
    return decodeBase64(padded);
  } catch {
    return null;
  }
}

function claimsValid(claims: Record<string, unknown>, projectId: string, nowS: number): boolean {
  const { aud, iss, exp, iat, sub, email } = claims;
  return (
    aud === projectId &&
    iss === `https://securetoken.google.com/${projectId}` &&
    typeof exp === "number" &&
    exp > nowS &&
    typeof iat === "number" &&
    iat <= nowS + MAX_CLOCK_SKEW_S &&
    typeof sub === "string" &&
    sub.length > 0 &&
    sub.length <= MAX_UID_CHARS &&
    typeof email === "string"
  );
}

export async function verifyIdToken(token: string, projectId: string, keys: GoogleKeys, now: number): Promise<VerifiedUser | null> {
  if (token.length > MAX_TOKEN_CHARS) return null;
  const parts = token.split(".");
  if (parts.length !== 3) return null;
  const [headerPart, payloadPart, signaturePart] = parts;
  const header = parseJson(headerPart);
  const claims = parseJson(payloadPart);
  if (header?.alg !== "RS256" || typeof header.kid !== "string" || claims === null) return null;
  if (!claimsValid(claims, projectId, Math.floor(now / 1000))) return null;
  const signature = base64UrlBytes(signaturePart);
  if (signature === null) return null;
  const key = await keys.key(header.kid, now);
  if (key === null) return null;
  const signed = new TextEncoder().encode(`${headerPart}.${payloadPart}`);
  if (!(await crypto.subtle.verify(RSA, key, signature, signed))) return null;
  return {
    uid: claims.sub as string,
    email: claims.email as string,
    emailVerified: claims.email_verified === true,
    authTime: typeof claims.auth_time === "number" ? claims.auth_time : 0,
  };
}
