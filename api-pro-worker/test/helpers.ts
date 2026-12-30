import { chacha20poly1305 } from "@noble/ciphers/chacha.js";
import { ed25519 } from "@noble/curves/ed25519.js";
import { hmac } from "@noble/hashes/hmac.js";
import { sha256 } from "@noble/hashes/sha2.js";
import { bytesToHex } from "@noble/hashes/utils.js";
import { vi } from "vitest";
import { ClaimSession } from "../src/claim";
import { GoogleKeys } from "../src/firebase";
import { DailyCounter } from "../src/daily";
import type { CacheLike, Deps, Env } from "../src/env";
import { RateLimiter } from "../src/limiter";
import { deriveKeys, buildHeader, opaquePath } from "../src/seal";
import { encodeBase64 } from "../src/b64";
import vectorsJson from "./fixtures/sealed-vectors.json";

export const vectors = vectorsJson as {
  payloadKey: string;
  signingPublicKeys: Record<string, string>;
  vectors: { name: string; logical: string; issued: number; kid: number; plaintext: string | null; envelope: string }[];
};

export const MASTER = Uint8Array.from(Buffer.from(vectors.payloadKey, "base64"));
export const SEEDS: Record<number, Uint8Array> = {
  1: Uint8Array.from({ length: 32 }, (_, i) => 200 + i),
  2: Uint8Array.from({ length: 32 }, (_, i) => 10 + i),
};
export const feedKeys = deriveKeys(MASTER);
export const NOW = 1_792_051_300_000;
export const ISSUED = Math.floor(NOW / 1000) - 60;

export function seal(logical: string, doc: unknown, issued = ISSUED, kid = 1, nonceByte = 7) {
  const nonce = new Uint8Array(12).fill(nonceByte);
  const aad = buildHeader(logical, issued, nonce, kid);
  const ciphertext = chacha20poly1305(feedKeys.encKey, nonce, aad).encrypt(new TextEncoder().encode(JSON.stringify(doc)));
  const signed = new Uint8Array(aad.length + ciphertext.length);
  signed.set(aad);
  signed.set(ciphertext, aad.length);
  return {
    v: 2,
    kid,
    issued,
    nonce: encodeBase64(nonce),
    ciphertext: encodeBase64(ciphertext),
    sig: encodeBase64(ed25519.sign(signed, SEEDS[kid])),
  };
}

export class FakeKV {
  data = new Map<string, string>();
  ttl = new Map<string, number | undefined>();
  expiration = new Map<string, number | undefined>();
  metadata = new Map<string, unknown>();
  async get(key: string, options?: { type?: string }) {
    const v = this.data.get(key);
    if (v === undefined) return null;
    return options?.type === "json" ? JSON.parse(v) : v;
  }
  async put(key: string, value: string, options?: { expirationTtl?: number; expiration?: number; metadata?: unknown }) {
    this.data.set(key, value);
    this.ttl.set(key, options?.expirationTtl);
    this.expiration.set(key, options?.expiration);
    this.metadata.set(key, options?.metadata);
  }
  async delete(key: string) {
    this.data.delete(key);
  }
  async list({ prefix = "" }: { prefix?: string } = {}) {
    return { keys: [...this.data.keys()].filter((name) => name.startsWith(prefix)).map((name) => ({ name, metadata: this.metadata.get(name) })), list_complete: true };
  }
}

export interface FakeObject {
  fetch(r: Request): Promise<Response>;
  alarm?(): Promise<void>;
}

export function fakeNamespace(make: (state: DurableObjectState) => FakeObject) {
  const objs = new Map<string, FakeObject>();
  const alarms = new Map<string, number>();
  const stores = new Map<string, Map<string, unknown>>();
  return {
    objs,
    alarms,
    stores,
    idFromName: (n: string) => n,
    get: (id: string) => {
      let o = objs.get(id);
      if (!o) {
        const m = new Map<string, unknown>();
        stores.set(id, m);
        const state = {
          storage: {
            get: async (k: string) => m.get(k),
            put: async (k: string, v: unknown) => void m.set(k, v),
            delete: async (k: string) => void m.delete(k),
            deleteAll: async () => void m.clear(),
            setAlarm: async (t: number) => void alarms.set(id, t),
            getAlarm: async () => alarms.get(id) ?? null,
          },
        } as unknown as DurableObjectState;
        const made = make(state);
        const ring = made.alarm?.bind(made);
        if (ring) {
          made.alarm = () => {
            alarms.delete(id);
            return ring();
          };
        }
        o = made;
        objs.set(id, o);
      }
      const obj = o;
      return { fetch: (url: string, init: RequestInit) => obj.fetch(new Request(url, init)) };
    },
  } as unknown as DurableObjectNamespace & {
    objs: Map<string, FakeObject>;
    alarms: Map<string, number>;
    stores: Map<string, Map<string, unknown>>;
  };
}

export function makeCache(): CacheLike {
  const store = new Map<string, string>();
  return {
    match: async (k) => (store.has(k) ? new Response(store.get(k)) : undefined),
    put: async (k, r) => void store.set(k, await r.text()),
  };
}

export function makeEnv(overrides: Partial<Env> = {}): Env & { KEYS: FakeKV } {
  const kv = new FakeKV();
  const env = {
    KEYS: kv,
    DAILY: fakeNamespace((s) => new DailyCounter(s)),
    CLAIM: undefined as unknown as DurableObjectNamespace,
    LIMITER: fakeNamespace((s) => new RateLimiter(s)),
    FEED_BASE: "https://feed.test",
    SIGNING_PUBLIC_KEYS: JSON.stringify(vectors.signingPublicKeys),
    PRICE_STARTER: "price_starter",
    PRICE_PRO: "price_pro",
    LIMIT_STARTER: "3",
    LIMIT_PRO: "10000",
    LIMIT_BUSINESS: "100000",
    ALLOWED_ORIGINS: "https://gheymatapp.com,https://www.gheymatapp.com",
    SITE_URL: "https://gheymatapp.com",
    STRIPE_SECRET_KEY: "sk_test_fake",
    STRIPE_WEBHOOK_SECRET: "whsec_fake",
    GHEYMAT_PAYLOAD_KEY: vectors.payloadKey,
    ...overrides,
  } as unknown as Env & { KEYS: FakeKV };
  if (!overrides.CLAIM) {
    (env as { CLAIM: DurableObjectNamespace }).CLAIM = fakeNamespace((s) => new ClaimSession(s, env));
  }
  return env;
}

export function makeDeps(now = NOW): Deps & { clock: { t: number } } {
  const clock = { t: now };
  return { now: () => clock.t, cache: makeCache(), keys: new GoogleKeys(stubKeyFetch()), clock };
}

export function stubKeyFetch(): typeof fetch {
  return async () => new Response("{}", { status: 503 });
}

export const LATEST = {
  seq: 1,
  fetchedAt: "2026-10-15T08:00:12Z",
  sourceModified: "October 15, 2026 11:30",
  source: "hidden-source",
  flags: ["static"],
  rates: [
    { code: "usd", kind: "currency", unit: 1, quote: "toman", buy: 265000, sell: 265200, price: null, en: "US Dollar", fa: "دلار", flag: "us", icon: "/icons/flags/1/us.png", source: "hidden-source", fetchedAt: "x", computed: false },
    { code: "btc", kind: "crypto", unit: 1, quote: "usd", buy: null, sell: null, price: 90000, usdPrice: 90000, tomanPrice: 23850000000, en: "Bitcoin", fa: "بیت", flag: "", computed: true },
  ],
};
export const HISTORY = {
  code: "usd",
  days: 3,
  source: "hidden-source",
  points: [
    { date: "2026-10-13", price: 1, buy: 1, sell: 2, source: "hidden-source" },
    { date: "2026-10-14", price: 2 },
    { date: "2026-10-15", price: 3 },
  ],
};
export const FORECAST = {
  code: "usd",
  generatedAt: "2026-10-15T08:00:00Z",
  basis: { date: "2026-10-15", price: 265000 },
  horizonDays: 7,
  target: "2026-10-22",
  likely: 266000,
  low: 260000,
  high: 270000,
  coverage: 0.8,
  signals: { a: 1 },
  track: { t: 1 },
  method: "fhs",
  error: "e",
  reason: "r",
  url: "http://x",
  title: "t",
  headline: "h",
};

export function feedFetch(docs: Record<string, { doc?: unknown; envelope?: unknown; status?: number }>) {
  const byPath = new Map<string, { doc?: unknown; envelope?: unknown; status?: number; logical: string }>();
  for (const [logical, entry] of Object.entries(docs)) byPath.set(opaquePath(feedKeys.pathKey, logical), { ...entry, logical });
  return (url: string): Response | null => {
    if (!url.startsWith("https://feed.test/")) return null;
    const entry = byPath.get(url.slice("https://feed.test/".length));
    if (!entry) return new Response("nope", { status: 404 });
    if (entry.status) return new Response("err", { status: entry.status });
    return new Response(JSON.stringify(entry.envelope ?? seal(entry.logical, entry.doc)));
  };
}

export function stubFetch(handlers: ((url: string, init?: RequestInit) => Response | Promise<Response | null> | null)[]) {
  const calls: { url: string; init?: RequestInit }[] = [];
  const fn = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    calls.push({ url, init });
    for (const h of handlers) {
      const r = await h(url, init);
      if (r) return r;
    }
    return new Response("unhandled", { status: 599 });
  });
  vi.stubGlobal("fetch", fn);
  return calls;
}

export function stripeSignature(body: string, secret: string, t: number): string {
  const v1 = bytesToHex(hmac(sha256, new TextEncoder().encode(secret), new TextEncoder().encode(`${t}.${body}`)));
  return `t=${t},v1=${v1}`;
}

export async function provision(env: Env & { KEYS: FakeKV }, plan = "starter", status = "active") {
  const { newKey, sha256Hex } = await import("../src/keys");
  const key = newKey();
  const hash = await sha256Hex(key);
  await env.KEYS.put(
    `key:${hash}`,
    JSON.stringify({ plan, status, stripeCustomer: "cus_1", stripeSubscription: "sub_1", created: 1 }),
  );
  await env.KEYS.put("sub:sub_1", hash);
  return { key, hash };
}

export const api = (path: string, key?: string, init: RequestInit = {}) =>
  new Request(`https://data.test${path}`, {
    ...init,
    headers: { ...(key ? { authorization: `Bearer ${key}` } : {}), ...(init.headers as Record<string, string> | undefined) },
  });

export function failPutOnce(kv: FakeKV, prefix: string) {
  const put = kv.put.bind(kv);
  let failed = false;
  vi.spyOn(kv, "put").mockImplementation(async (key, value, options) => {
    if (!failed && key.startsWith(prefix)) {
      failed = true;
      throw new Error("kv");
    }
    return put(key, value, options);
  });
}
