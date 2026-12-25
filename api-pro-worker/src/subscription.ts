import { callAccountOp } from "./claim";
import type { Env } from "./env";
import { applyKeyOp, closedRecord, finishChange, getRecord, keyStatusFor, putRecord, refuse, type KeyOp, type KeyRecord, type KeyResult, type Tier, type Written } from "./keys";
import { isEnding, retrieveSubscription, StripeError, type StripeSubscription } from "./stripe";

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
  renews: boolean;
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

function withAccountFields(stored: KeyRecord | null, own: KeyRecord | null): KeyRecord | null {
  if (stored === null || own === null) return stored ?? own;
  return { ...stored, ips: own.ips, uid: own.uid, hint: own.hint ?? stored.hint };
}

async function refresh(env: Env, storage: DurableObjectStorage, id: string, claimed?: Held, fallback?: string): Promise<Refreshed | null> {
  let remote: StripeSubscription;
  try {
    remote = await retrieveSubscription(env, id);
  } catch (error) {
    if (claimed || !(error instanceof StripeError && error.status === 404)) throw error;
    remote = { status: "canceled" };
  }
  if (typeof remote.status !== "string") throw new Error("subscription without status");
  const held = (await storage.get<Held>("held")) ?? null;
  const issue = claimed && held?.retired?.includes(claimed.hash) ? undefined : claimed;
  const mapped = await env.KEYS.get(`sub:${id}`);
  const previous = currentHash(held, mapped);
  const hash = issue?.hash ?? previous ?? fallback ?? null;
  if (hash === null) return null;
  const stored = await getRecord(env, hash);
  const own = held?.hash === hash ? held.record : null;
  const base = withAccountFields(stored, own) ?? issue?.record;
  if (!base) return null;
  const terminal = own?.status === "revoked" || stored?.status === "revoked";
  const periodEnd = remote.current_period_end ?? remote.items?.data?.[0]?.current_period_end;
  const record: KeyRecord = {
    ...base,
    status: terminal ? "revoked" : keyStatusFor(remote.status),
    plan: planForPrice(env, remote) ?? base.plan,
    cancelAtPeriodEnd: isEnding(remote),
    ...(typeof periodEnd === "number" ? { periodEnd } : {}),
  };
  const ended = keyStatusFor(remote.status) === "revoked";
  return { hash, previous, record: ended ? closedRecord(record) : record, held, mapped, renews: !ended && !isEnding(remote) };
}

async function store(env: Env, storage: DurableObjectStorage, prior: Refreshed, next: Written): Promise<string[]> {
  const wanted = JSON.stringify(next.record);
  const known = [await getRecord(env, next.hash), ...(prior.held?.hash === next.hash ? [prior.held.record] : [])];
  if (known.some((record) => JSON.stringify(record) !== wanted)) await putRecord(env, next.hash, next.record);
  const dropped = prior.previous !== null && prior.previous !== next.hash ? [prior.previous] : [];
  const retired = [...(prior.held?.retired ?? []), ...dropped].slice(-RETIRED_LIMIT);
  await storage.put("held", { hash: next.hash, record: next.record, retired });
  return retired;
}

async function follow(env: Env, id: string, prior: Refreshed, next: Written, retired: string[]): Promise<void> {
  if (prior.mapped !== next.hash) await env.KEYS.put(`sub:${id}`, next.hash);
  if (retired.length > 0 && next.record.uid) await callAccountOp(env.CLAIM, next.record.uid, { op: "follow", retired, hash: next.hash });
  for (const hash of retired) await revoke(env, hash, prior.held);
}

async function revoke(env: Env, hash: string, held: Held | null): Promise<void> {
  const old = (await getRecord(env, hash)) ?? (held?.hash === hash ? held.record : null);
  if (old !== null && old.status !== "revoked") await putRecord(env, hash, closedRecord(old));
}

export async function syncSubscription(env: Env, storage: DurableObjectStorage, id: string, issue?: Held): Promise<KeyRecord | null> {
  const prior = await refresh(env, storage, id, issue);
  if (prior === null) return null;
  await follow(env, id, prior, prior, await store(env, storage, prior, prior));
  return prior.record;
}

export async function keyOperation(env: Env, storage: DurableObjectStorage, id: string, op: KeyOp): Promise<KeyResult> {
  const prior = await refresh(env, storage, id, undefined, op.type === "link" ? op.hash : undefined);
  if (prior === null) return { ok: false, status: 409, error: "no_key" };
  const refused = op.type === "close" && prior.renews && prior.record.uid === op.uid;
  const result = refused ? refuse(409, "subscription_active") : applyKeyOp(op, prior.hash, prior.record);
  if (op.type === "close" && op.check) return result;
  const next = result.ok ? result : prior;
  const retired = await store(env, storage, prior, next);
  await finishChange(`subscription=${id}`, () => follow(env, id, prior, next, retired));
  return result;
}
