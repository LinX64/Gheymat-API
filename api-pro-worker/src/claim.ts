import type { Env } from "./env";
import { isTier, newKey, sha256Hex, type KeyRecord } from "./keys";
import { retrieveSession, StripeError } from "./stripe";

export interface ClaimOutcome {
  status: number;
  body: { key: string; plan: string } | { error: string };
}

const ACTIVE = ["active", "trialing"];

export class ClaimSession {
  private state: DurableObjectState;
  private env: Env;
  private tail: Promise<unknown> = Promise.resolve();

  constructor(state: DurableObjectState, env: Env) {
    this.state = state;
    this.env = env;
  }

  async fetch(request: Request): Promise<Response> {
    const { sessionId } = (await request.json()) as { sessionId: string };
    const run = this.tail.then(() => this.claim(sessionId));
    this.tail = run.catch(() => undefined);
    const outcome = await run;
    return Response.json(outcome.body, { status: outcome.status });
  }

  private async claim(sessionId: string): Promise<ClaimOutcome> {
    if (await this.state.storage.get<boolean>("claimed")) return { status: 410, body: { error: "already_claimed" } };
    let session;
    try {
      session = await retrieveSession(this.env, sessionId);
    } catch (error) {
      if (error instanceof StripeError && error.status === 404) return { status: 404, body: { error: "unknown_session" } };
      return { status: 503, body: { error: "data_unavailable" } };
    }
    if (session.status !== "complete" || !["paid", "no_payment_required"].includes(session.payment_status ?? "")) {
      return { status: 402, body: { error: "payment_required" } };
    }
    const subscription = typeof session.subscription === "object" && session.subscription !== null ? session.subscription : null;
    const tier = session.metadata?.tier;
    if (!subscription || typeof subscription.id !== "string" || !isTier(tier) || typeof session.customer !== "string") {
      return { status: 503, body: { error: "data_unavailable" } };
    }
    if (!subscription.status || !ACTIVE.includes(subscription.status)) {
      return { status: 409, body: { error: "not_active" } };
    }
    const key = (await this.state.storage.get<string>("pending")) ?? newKey();
    await this.state.storage.put("pending", key);
    const hash = await sha256Hex(key);
    const record: KeyRecord = {
      plan: tier,
      status: "active",
      stripeCustomer: session.customer,
      stripeSubscription: subscription.id,
      created: Math.floor(Date.now() / 1000),
    };
    await this.env.KEYS.put(`key:${hash}`, JSON.stringify(record));
    await this.env.KEYS.put(`sub:${subscription.id}`, hash);
    await this.state.storage.put("claimed", true);
    await this.state.storage.delete("pending");
    return { status: 200, body: { key, plan: tier } };
  }
}

export async function callClaim(ns: DurableObjectNamespace, sessionId: string): Promise<Response> {
  const stub = ns.get(ns.idFromName(sessionId));
  return stub.fetch("https://claim.internal/", { method: "POST", body: JSON.stringify({ sessionId }) });
}
