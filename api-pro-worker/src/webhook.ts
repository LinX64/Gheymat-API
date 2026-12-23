import { callSync } from "./claim";
import type { Env } from "./env";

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

export async function handleEvent(env: Env, event: StripeEvent): Promise<"handled" | "duplicate"> {
  if (typeof event.id !== "string" || typeof event.type !== "string") throw new Error("malformed event");
  const seen = `evt:${event.id}`;
  if ((await env.KEYS.get(seen)) !== null) return "duplicate";
  const subscription = subscriptionId(event.type, event.data?.object ?? {});
  if (subscription !== null) await callSync(env.CLAIM, subscription);
  if (event.type === "invoice.payment_failed") console.log(`payment_failed event=${event.id}`);
  await env.KEYS.put(seen, "1", { expirationTtl: EVENT_TTL_SECONDS });
  return "handled";
}
