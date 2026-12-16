import type { Env } from "./env";
import { getRecord, isTier, keyStatusFor, newKey, nextStatus, putRecord, sha256Hex, type KeyRecord, type Tier } from "./keys";
import { constantTimeEqual, retrieveSession, retrieveSubscription, StripeError } from "./stripe";

export interface ClaimOutcome {
  status: number;
  body: { key: string; plan: string } | { error: string };
}

interface Pending {
  key: string;
  plan: Tier;
  nonceHash: string;
  customer: string;
  subscription: string;
  settled: boolean;
}

const ACTIVE = ["active", "trialing"];
const PENDING_TTL_MS = 24 * 60 * 60 * 1000;

export class ClaimSession {
  private state: DurableObjectState;
  private env: Env;
  private tail: Promise<unknown> = Promise.resolve();

  constructor(state: DurableObjectState, env: Env) {
    this.state = state;
    this.env = env;
  }

  async fetch(request: Request): Promise<Response> {
    const { sessionId, nonce } = (await request.json()) as { sessionId: string; nonce: string };
    const run = this.tail.then(() => this.claim(sessionId, nonce));
    this.tail = run.catch(() => undefined);
    const outcome = await run;
    return Response.json(outcome.body, { status: outcome.status });
  }

  async alarm(): Promise<void> {
    await this.state.storage.delete("pending");
  }

  private async claim(sessionId: string, nonce: string): Promise<ClaimOutcome> {
    const nonceHash = await sha256Hex(nonce);
    const pending = await this.state.storage.get<Pending>("pending");
    if (pending) {
      if (!constantTimeEqual(pending.nonceHash, nonceHash)) return { status: 403, body: { error: "forbidden" } };
      if (!pending.settled) {
        const failure = await this.settle(pending);
        if (failure) return failure;
      }
      return { status: 200, body: { key: pending.key, plan: pending.plan } };
    }
    if (await this.state.storage.get<boolean>("claimed")) return { status: 410, body: { error: "already_claimed" } };
    let session;
    try {
      session = await retrieveSession(this.env, sessionId);
    } catch (error) {
      if (error instanceof StripeError && error.status === 404) return { status: 404, body: { error: "unknown_session" } };
      return { status: 503, body: { error: "data_unavailable" } };
    }
    if (!constantTimeEqual(session.metadata?.claim_hash ?? "", nonceHash)) return { status: 403, body: { error: "forbidden" } };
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
    const issued: Pending = {
      key: newKey(),
      plan: tier,
      nonceHash,
      customer: session.customer,
      subscription: subscription.id,
      settled: false,
    };
    await this.state.storage.put("pending", issued);
    await this.state.storage.put("claimed", true);
    await this.state.storage.setAlarm(Date.now() + PENDING_TTL_MS);
    const failure = await this.settle(issued);
    if (failure) return failure;
    return { status: 200, body: { key: issued.key, plan: issued.plan } };
  }

  private async settle(pending: Pending): Promise<ClaimOutcome | null> {
    const hash = await sha256Hex(pending.key);
    const prior = await this.env.KEYS.get(`sub:${pending.subscription}`);
    if (prior !== null && prior !== hash) {
      const old = await getRecord(this.env, prior);
      if (old && old.status !== "revoked") await putRecord(this.env, prior, { ...old, status: "revoked" });
    }
    const existing = await getRecord(this.env, hash);
    const record: KeyRecord = existing ?? {
      plan: pending.plan,
      status: "active",
      stripeCustomer: pending.customer,
      stripeSubscription: pending.subscription,
      created: Math.floor(Date.now() / 1000),
    };
    if (!existing) await putRecord(this.env, hash, record);
    await this.env.KEYS.put(`sub:${pending.subscription}`, hash);
    let status;
    try {
      status = (await retrieveSubscription(this.env, pending.subscription)).status;
    } catch {
      return { status: 503, body: { error: "data_unavailable" } };
    }
    if (typeof status !== "string") return { status: 503, body: { error: "data_unavailable" } };
    const wanted = nextStatus(record.status, keyStatusFor(status));
    if (wanted !== record.status) await putRecord(this.env, hash, { ...record, status: wanted });
    await this.state.storage.put("pending", { ...pending, settled: true });
    return null;
  }
}

export async function callClaim(ns: DurableObjectNamespace, sessionId: string, nonce: string): Promise<Response> {
  const stub = ns.get(ns.idFromName(sessionId));
  return stub.fetch("https://claim.internal/", { method: "POST", body: JSON.stringify({ sessionId, nonce }) });
}
