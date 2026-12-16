import type { Env } from "./env";
import { keyStatusFor, nextStatus, putRecord, recordBySubscription, type Tier } from "./keys";
import { retrieveSubscription, StripeError, type StripeSubscription } from "./stripe";

const EVENT_TTL_SECONDS = 7 * 24 * 60 * 60;

interface StripeEvent {
  id?: string;
  type?: string;
  data?: { object?: Record<string, unknown> };
}

function subscriptionId(type: string, object: Record<string, unknown>): string | null {
  if (type === "customer.subscription.updated" || type === "customer.subscription.deleted") {
    return typeof object.id === "string" ? object.id : null;
  }
  if (type === "invoice.payment_failed") {
    const parent = object.parent as { subscription_details?: { subscription?: unknown } } | null | undefined;
    const ref = object.subscription ?? parent?.subscription_details?.subscription;
    if (typeof ref === "string") return ref;
    const nested = (ref as { id?: unknown } | null)?.id;
    return typeof nested === "string" ? nested : null;
  }
  return null;
}

function planForPrice(env: Env, subscription: StripeSubscription): Tier | null {
  const price = subscription.items?.data?.[0]?.price?.id;
  if (!price) return null;
  if (price === env.PRICE_STARTER) return "starter";
  if (price === env.PRICE_PRO) return "pro";
  return null;
}

async function reconcile(env: Env, id: string): Promise<void> {
  let remote: StripeSubscription;
  try {
    remote = await retrieveSubscription(env, id);
  } catch (error) {
    if (!(error instanceof StripeError && error.status === 404)) throw error;
    remote = { status: "canceled" };
  }
  if (typeof remote.status !== "string") throw new Error("subscription without status");
  const found = await recordBySubscription(env, id);
  if (!found) return;
  const status = nextStatus(found.record.status, keyStatusFor(remote.status));
  const plan = planForPrice(env, remote) ?? found.record.plan;
  if (status === found.record.status && plan === found.record.plan) return;
  await putRecord(env, found.hash, { ...found.record, status, plan });
}

export async function handleEvent(env: Env, event: StripeEvent): Promise<"handled" | "duplicate"> {
  if (typeof event.id !== "string" || typeof event.type !== "string") throw new Error("malformed event");
  const seen = `evt:${event.id}`;
  if ((await env.KEYS.get(seen)) !== null) return "duplicate";
  const subscription = subscriptionId(event.type, event.data?.object ?? {});
  if (subscription !== null) await reconcile(env, subscription);
  if (event.type === "invoice.payment_failed") console.log(`payment_failed event=${event.id}`);
  await env.KEYS.put(seen, "1", { expirationTtl: EVENT_TTL_SECONDS });
  return "handled";
}
