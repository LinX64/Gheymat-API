import type { Env } from "./env";
import { applyKeyOp, getRecord, keyStatusFor, putRecord, type KeyOp, type KeyRecord, type KeyResult, type Tier, type Written } from "./keys";
import { retrieveSubscription, StripeError, type StripeSubscription } from "./stripe";

export interface Held {
  hash: string;
  record: KeyRecord;
  retired?: string[];
}

interface Refreshed {
  hash: string;
  previous: string | null;
  record: KeyRecord;
  held: Held | null;
  mapped: string | null;
}

const RETIRED_LIMIT = 10;

function planForPrice(env: Env, subscription: StripeSubscription): Tier | null {
  const price = subscription.items?.data?.[0]?.price?.id;
  if (!price) return null;
  if (price === env.PRICE_STARTER) return "starter";
  if (price === env.PRICE_PRO) return "pro";
  return null;
}

function currentHash(held: Held | null, mapped: string | null): string | null {
  if (held === null) return mapped;
  if (mapped === null || (held.retired ?? []).includes(mapped)) return held.hash;
  return mapped;
}

async function refresh(env: Env, storage: DurableObjectStorage, id: string, issue?: Held, fallback?: string): Promise<Refreshed | null> {
  let remote: StripeSubscription;
  try {
    remote = await retrieveSubscription(env, id);
  } catch (error) {
    if (issue || !(error instanceof StripeError && error.status === 404)) throw error;
    remote = { status: "canceled" };
  }
  if (typeof remote.status !== "string") throw new Error("subscription without status");
  const held = (await storage.get<Held>("held")) ?? null;
  const mapped = await env.KEYS.get(`sub:${id}`);
  const previous = currentHash(held, mapped);
  const hash = issue?.hash ?? previous ?? fallback ?? null;
  if (hash === null) return null;
  const stored = await getRecord(env, hash);
  const own = held?.hash === hash ? held.record : null;
  const base = own ?? stored ?? issue?.record;
  if (!base) return null;
  const terminal = own?.status === "revoked" || stored?.status === "revoked";
  const periodEnd = remote.current_period_end ?? remote.items?.data?.[0]?.current_period_end;
  const record: KeyRecord = {
    ...base,
    status: terminal ? "revoked" : keyStatusFor(remote.status),
    plan: planForPrice(env, remote) ?? base.plan,
    cancelAtPeriodEnd: remote.cancel_at_period_end === true || typeof remote.cancel_at === "number",
    ...(typeof periodEnd === "number" ? { periodEnd } : {}),
  };
  return { hash, previous, record, held, mapped };
}

async function commit(env: Env, storage: DurableObjectStorage, id: string, prior: Refreshed, next: Written): Promise<void> {
  if (next.revoke) await putRecord(env, next.revoke.hash, next.revoke.record);
  const dropped = prior.previous !== null && prior.previous !== next.hash ? [prior.previous] : [];
  const retired = [...(prior.held?.retired ?? []), ...dropped].slice(-RETIRED_LIMIT);
  await storage.put("held", { hash: next.hash, record: next.record, retired });
  const current = await getRecord(env, next.hash);
  if (JSON.stringify(current) !== JSON.stringify(next.record)) await putRecord(env, next.hash, next.record);
  if (prior.mapped !== next.hash) await env.KEYS.put(`sub:${id}`, next.hash);
}

async function revokedCopy(env: Env, hash: string): Promise<{ hash: string; record: KeyRecord } | undefined> {
  const old = await getRecord(env, hash);
  return old === null || old.status === "revoked" ? undefined : { hash, record: { ...old, status: "revoked" } };
}

export async function syncSubscription(env: Env, storage: DurableObjectStorage, id: string, issue?: Held): Promise<KeyRecord | null> {
  const prior = await refresh(env, storage, id, issue);
  if (prior === null) return null;
  const revoke = prior.previous !== null && prior.previous !== prior.hash ? await revokedCopy(env, prior.previous) : undefined;
  await commit(env, storage, id, prior, { hash: prior.hash, record: prior.record, revoke });
  return prior.record;
}

export async function keyOperation(env: Env, storage: DurableObjectStorage, id: string, op: KeyOp): Promise<KeyResult> {
  const prior = await refresh(env, storage, id, undefined, op.type === "link" ? op.hash : undefined);
  if (prior === null) return { ok: false, status: 409, error: "no_key" };
  const result = applyKeyOp(op, prior.hash, prior.record);
  await commit(env, storage, id, prior, result.ok ? result : { hash: prior.hash, record: prior.record });
  return result;
}
