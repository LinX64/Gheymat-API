import type { Env } from "./env";
import { getRecord, keyStatusFor, nextStatus, putRecord, type KeyRecord, type Tier } from "./keys";
import { retrieveSubscription, StripeError, type StripeSubscription } from "./stripe";

export interface Held {
  hash: string;
  record: KeyRecord;
}

function planForPrice(env: Env, subscription: StripeSubscription): Tier | null {
  const price = subscription.items?.data?.[0]?.price?.id;
  if (!price) return null;
  if (price === env.PRICE_STARTER) return "starter";
  if (price === env.PRICE_PRO) return "pro";
  return null;
}

export async function syncSubscription(env: Env, storage: DurableObjectStorage, id: string, issue?: Held): Promise<KeyRecord | null> {
  let remote: StripeSubscription;
  try {
    remote = await retrieveSubscription(env, id);
  } catch (error) {
    if (issue || !(error instanceof StripeError && error.status === 404)) throw error;
    remote = { status: "canceled" };
  }
  if (typeof remote.status !== "string") throw new Error("subscription without status");
  const held = await storage.get<Held>("held");
  const mapped = await env.KEYS.get(`sub:${id}`);
  const prior = mapped ?? held?.hash;
  const hash = issue?.hash ?? prior;
  if (!hash) return null;
  if (prior && prior !== hash) {
    const old = await getRecord(env, prior);
    if (old && old.status !== "revoked") await putRecord(env, prior, { ...old, status: "revoked" });
  }
  const stored = await getRecord(env, hash);
  const own = held?.hash === hash ? held.record : null;
  const base = stored ?? own ?? issue?.record;
  if (!base) return null;
  const known = own?.status === "revoked" ? "revoked" : base.status;
  const periodEnd = remote.current_period_end ?? remote.items?.data?.[0]?.current_period_end;
  const record: KeyRecord = {
    ...base,
    status: nextStatus(known, keyStatusFor(remote.status)),
    plan: planForPrice(env, remote) ?? base.plan,
    cancelAtPeriodEnd: remote.cancel_at_period_end === true || typeof remote.cancel_at === "number",
    ...(typeof periodEnd === "number" ? { periodEnd } : {}),
  };
  await storage.put("held", { hash, record });
  const same = (other: KeyRecord | null) =>
    other !== null &&
    other.status === record.status &&
    other.plan === record.plan &&
    other.periodEnd === record.periodEnd &&
    other.cancelAtPeriodEnd === record.cancelAtPeriodEnd;
  if (!same(stored) || (own && !same(own))) await putRecord(env, hash, record);
  if (mapped !== hash) await env.KEYS.put(`sub:${id}`, hash);
  return record;
}
