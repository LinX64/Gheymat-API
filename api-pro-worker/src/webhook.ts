import type { Env } from "./env";
import { setKeyStatusBySubscription } from "./keys";

const TERMINAL = ["canceled", "incomplete_expired"];
const DISABLING = ["unpaid", "past_due", ...TERMINAL];
const TERMINAL_MARKER = "canceled";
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
    const stored = await env.KEYS.get(orderKey);
    if (stored !== TERMINAL_MARKER) {
      const latest = Number(stored ?? 0);
      if (TERMINAL.includes(status)) {
        await setKeyStatusBySubscription(env, subscription, ["active"], "disabled");
        await env.KEYS.put(orderKey, TERMINAL_MARKER, { expirationTtl: EVENT_TTL_SECONDS * 4 });
      } else if (created >= latest) {
        let applied = false;
        if (DISABLING.includes(status)) {
          await setKeyStatusBySubscription(env, subscription, ["active"], "disabled");
          applied = true;
        } else if (RESTORING.includes(status) && created > latest) {
          await setKeyStatusBySubscription(env, subscription, ["disabled"], "active");
          applied = true;
        }
        if (applied && created > 0) await env.KEYS.put(orderKey, String(created), { expirationTtl: EVENT_TTL_SECONDS * 4 });
      }
    }
  } else if (event.type === "invoice.payment_failed") {
    console.log(`payment_failed event=${event.id}`);
  }
  await env.KEYS.put(seen, "1", { expirationTtl: EVENT_TTL_SECONDS });
  return "handled";
}
