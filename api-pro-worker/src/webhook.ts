import type { Env } from "./env";
import { setKeyStatusBySubscription } from "./keys";

const DISABLING = ["canceled", "unpaid", "past_due", "incomplete_expired"];
const RESTORING = ["active", "trialing"];
const EVENT_TTL_SECONDS = 7 * 24 * 60 * 60;

interface StripeEvent {
  id?: string;
  type?: string;
  created?: number;
  data?: { object?: Record<string, unknown> };
}

export async function handleEvent(env: Env, event: StripeEvent): Promise<"handled" | "duplicate"> {
  if (typeof event.id !== "string" || typeof event.type !== "string") throw new Error("malformed event");
  const seen = `evt:${event.id}`;
  if ((await env.KEYS.get(seen)) !== null) return "duplicate";
  const object = event.data?.object ?? {};
  if (event.type === "customer.subscription.updated" || event.type === "customer.subscription.deleted") {
    const subscription = String(object.id);
    const status = event.type === "customer.subscription.deleted" ? "canceled" : String(object.status);
    const orderKey = `subts:${subscription}`;
    const created = typeof event.created === "number" ? event.created : 0;
    const latest = Number((await env.KEYS.get(orderKey)) ?? 0);
    if (created >= latest) {
      if (DISABLING.includes(status)) await setKeyStatusBySubscription(env, subscription, ["active"], "disabled");
      else if (RESTORING.includes(status)) await setKeyStatusBySubscription(env, subscription, ["disabled"], "active");
      if (created > 0) await env.KEYS.put(orderKey, String(created), { expirationTtl: EVENT_TTL_SECONDS * 4 });
    }
  } else if (event.type === "invoice.payment_failed") {
    console.log(`payment_failed event=${event.id}`);
  }
  await env.KEYS.put(seen, "1", { expirationTtl: EVENT_TTL_SECONDS });
  return "handled";
}
