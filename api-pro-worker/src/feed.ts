import { decodeBase64 } from "./b64";
import type { CacheLike, Env } from "./env";
import { readCapped } from "./http";
import { deriveKeys, EnvelopeError, MAX_ENVELOPE_BYTES, openEnvelope, opaquePath, type FeedKeys } from "./seal";

export const STALE_SECONDS = 2 * 60 * 60;
const CACHE_TTL_SECONDS = 60;
const FEED_TIMEOUT_MS = 5000;

export class FeedUnavailable extends Error {}
export class FeedNotFound extends Error {}

export interface FeedDocument {
  doc: unknown;
  issued: number;
}

const keyCache = new Map<string, FeedKeys>();

function feedKeys(env: Env): FeedKeys {
  const cached = keyCache.get(env.GHEYMAT_PAYLOAD_KEY);
  if (cached) return cached;
  const keys = deriveKeys(decodeBase64(env.GHEYMAT_PAYLOAD_KEY));
  keyCache.set(env.GHEYMAT_PAYLOAD_KEY, keys);
  return keys;
}

function publicKeys(env: Env): Record<string, Uint8Array> {
  const parsed = JSON.parse(env.SIGNING_PUBLIC_KEYS) as Record<string, string>;
  const out: Record<string, Uint8Array> = {};
  for (const [kid, value] of Object.entries(parsed)) out[kid] = decodeBase64(value);
  return out;
}

async function readEnvelope(response: Response): Promise<unknown> {
  const declared = Number(response.headers.get("content-length") ?? 0);
  if (declared > MAX_ENVELOPE_BYTES) throw new EnvelopeError("envelope too large");
  const body = await readCapped(response, MAX_ENVELOPE_BYTES);
  if (body === null) throw new EnvelopeError("envelope too large");
  return JSON.parse(body);
}

export async function loadFeed(env: Env, logical: string, cache: CacheLike, now: number): Promise<FeedDocument> {
  const cacheKey = `https://feed.cache.internal/${logical}`;
  const hit = await cache.match(cacheKey);
  if (hit) return (await hit.json()) as FeedDocument;
  let result: FeedDocument;
  try {
    const keys = feedKeys(env);
    const upstream = await fetch(`${env.FEED_BASE}/${opaquePath(keys.pathKey, logical)}`, {
      signal: AbortSignal.timeout(FEED_TIMEOUT_MS),
    });
    if (upstream.status === 404) throw new FeedNotFound(logical);
    if (!upstream.ok) throw new FeedUnavailable(`feed status ${upstream.status}`);
    const envelope = await readEnvelope(upstream);
    const seenKey = `seen:${logical}`;
    const lastRaw = await env.KEYS.get(seenKey);
    const last = lastRaw === null ? null : Number(lastRaw);
    result = openEnvelope(envelope, keys.encKey, publicKeys(env), logical, { now, lastAccepted: last });
    if (last === null || result.issued > last) {
      await env.KEYS.put(seenKey, String(result.issued)).catch(() => undefined);
    }
  } catch (error) {
    if (error instanceof FeedNotFound) throw error;
    throw new FeedUnavailable(error instanceof Error ? error.message : "feed error");
  }
  await cache.put(
    cacheKey,
    new Response(JSON.stringify(result), {
      headers: { "content-type": "application/json", "cache-control": `max-age=${CACHE_TTL_SECONDS}` },
    }),
  );
  return result;
}

export function isStale(issued: number, now: number): boolean {
  return now / 1000 - issued > STALE_SECONDS;
}
