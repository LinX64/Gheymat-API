import { accessOperation, grantOperation, type AccessPatch, type GrantCall } from "./access";
import { accountOperation, trialKeyOperation, type AccountCall, type AccountRecord } from "./accounts";
import { decodeBase64, encodeBase64 } from "./b64";
import type { Env } from "./env";
import { getRecord, isTier, newKey, refuse, sha256Hex, type KeyOp, type KeyRecord, type KeyResult, type Outcome, type Tier } from "./keys";
import { constantTimeEqual, retrieveSession, StripeError } from "./stripe";
import { keyOperation, syncSubscription, type Held } from "./subscription";
import { twoStepOperation, type TwoStepCall } from "./two-step";

export interface ClaimOutcome {
  status: number;
  body: { key: string; plan: string } | { error: string };
}

interface Pending {
  sealedKey: string;
  plan: Tier;
  nonceHash: string;
  customer: string;
  subscription: string;
  uid?: string;
  settled: boolean;
}

export interface PaidOrder {
  subscription: string;
  plan: Tier;
  customer: string;
}

const ACTIVE = ["active", "trialing"];
const PAID = ["paid", "no_payment_required"];
const PENDING_TTL_MS = 24 * 60 * 60 * 1000;
const REGISTER_TTL_MS = 2 * PENDING_TTL_MS;
export const LOCK_TTL_MS = 365 * PENDING_TTL_MS;
const IV_BYTES = 12;
const text = new TextEncoder();

async function claimCipherKey(nonce: string): Promise<CryptoKey> {
  const material = await crypto.subtle.importKey("raw", text.encode(nonce), "HKDF", false, ["deriveKey"]);
  return crypto.subtle.deriveKey(
    { name: "HKDF", hash: "SHA-256", salt: new Uint8Array(0), info: text.encode("claim-key") },
    material,
    { name: "AES-GCM", length: 256 },
    false,
    ["encrypt", "decrypt"],
  );
}

async function sealKey(nonce: string, key: string): Promise<string> {
  const iv = crypto.getRandomValues(new Uint8Array(IV_BYTES));
  const cipher = new Uint8Array(await crypto.subtle.encrypt({ name: "AES-GCM", iv }, await claimCipherKey(nonce), text.encode(key)));
  const out = new Uint8Array(IV_BYTES + cipher.length);
  out.set(iv);
  out.set(cipher, IV_BYTES);
  return encodeBase64(out);
}

async function openKey(nonce: string, sealed: string): Promise<string> {
  const bytes = decodeBase64(sealed);
  const plain = await crypto.subtle.decrypt(
    { name: "AES-GCM", iv: bytes.slice(0, IV_BYTES) },
    await claimCipherKey(nonce),
    bytes.slice(IV_BYTES),
  );
  return new TextDecoder().decode(plain);
}

export async function paidOrder(env: Env, sessionId: string, uid: string, timeoutMs?: number): Promise<PaidOrder | null> {
  let session: Awaited<ReturnType<typeof retrieveSession>>;
  try {
    session = await retrieveSession(env, sessionId, timeoutMs);
  } catch (error) {
    if (error instanceof StripeError && error.status === 404) return null;
    throw error;
  }
  const subscription = typeof session.subscription === "object" ? session.subscription : null;
  const plan = session.metadata?.tier;
  if (session.status !== "complete" || !PAID.includes(session.payment_status ?? "") || session.metadata?.uid !== uid) return null;
  if (typeof subscription?.id !== "string" || !ACTIVE.includes(subscription.status ?? "")) return null;
  if (!isTier(plan) || typeof session.customer !== "string") return null;
  return { subscription: subscription.id, plan, customer: session.customer };
}

function held(key: string, hash: string, order: PaidOrder, uid?: string): Held {
  return {
    hash,
    record: {
      plan: order.plan,
      status: "active",
      stripeCustomer: order.customer,
      stripeSubscription: order.subscription,
      created: Math.floor(Date.now() / 1000),
      hint: key.slice(-4),
      ...(uid ? { uid } : {}),
    },
  };
}

export class ClaimSession {
  private state: DurableObjectState;
  private env: Env;
  private tail: Promise<unknown> = Promise.resolve();

  constructor(state: DurableObjectState, env: Env) {
    this.state = state;
    this.env = env;
  }

  async fetch(request: Request): Promise<Response> {
    const { pathname } = new URL(request.url);
    if (pathname === "/register") {
      const { claimHash } = (await request.json()) as { claimHash: string };
      await this.register(claimHash);
      return Response.json({ registered: true });
    }
    if (pathname === "/sync") {
      const { subscription, issue } = (await request.json()) as { subscription: string; issue?: Held };
      return Response.json(await this.queue(() => syncSubscription(this.env, this.state.storage, subscription, issue)));
    }
    if (pathname === "/key") {
      const { subscription, op } = (await request.json()) as { subscription: string; op: KeyOp };
      return Response.json(await this.queue(() => keyOperation(this.env, this.state.storage, subscription, op)));
    }
    if (pathname === "/recover") {
      const { sessionId, uid } = (await request.json()) as { sessionId: string; uid: string };
      return Response.json(await this.queue(() => this.recover(sessionId, uid)));
    }
    if (pathname === "/trial-key") {
      const { op } = (await request.json()) as { op: KeyOp };
      return Response.json(await this.queue(() => trialKeyOperation(this.env, this.state.storage, op)));
    }
    if (pathname === "/account") {
      const call = (await request.json()) as AccountCall;
      return Response.json(await this.queue(() => accountOperation(this.env, this.state.storage, call)));
    }
    if (pathname === "/two-step") {
      const call = (await request.json()) as TwoStepCall;
      return Response.json(await this.queue(() => twoStepOperation(this.state.storage, call)));
    }
    if (pathname === "/access") {
      const { owner, patch } = (await request.json()) as { owner: string; patch: AccessPatch };
      return Response.json(await this.queue(() => accessOperation(this.env, this.state.storage, owner, patch)));
    }
    if (pathname === "/grant") {
      const call = (await request.json()) as GrantCall;
      return Response.json(await this.queue(() => grantOperation(this.env, this.state.storage, call)));
    }
    if (pathname === "/lock") return Response.json({ locked: await this.queue(() => this.lock()) });
    if (pathname === "/unlock") {
      await this.queue(() => this.state.storage.delete("locked"));
      return Response.json({ unlocked: true });
    }
    const { sessionId, nonce } = (await request.json()) as { sessionId: string; nonce: string };
    const outcome = await this.queue(() => this.claim(sessionId, nonce));
    return Response.json(outcome.body, { status: outcome.status });
  }

  async alarm(): Promise<void> {
    await this.queue(async () => {
      if ((await this.state.storage.getAlarm()) !== null) return;
      for (const name of ["pending", "registered", "locked", "twoStepNew"]) await this.state.storage.delete(name);
    });
  }

  private queue<T>(task: () => Promise<T>): Promise<T> {
    const run = this.tail.then(task);
    this.tail = run.catch(() => undefined);
    return run;
  }

  private async lock(): Promise<boolean> {
    if (await this.state.storage.get<boolean>("locked")) return false;
    await this.state.storage.setAlarm(Date.now() + LOCK_TTL_MS);
    await this.state.storage.put("locked", true);
    return true;
  }

  private async register(claimHash: string): Promise<void> {
    if (await this.state.storage.get<string>("registered")) return;
    await this.state.storage.put("registered", claimHash);
    await this.state.storage.setAlarm(Date.now() + REGISTER_TTL_MS);
  }

  private async claim(sessionId: string, nonce: string): Promise<ClaimOutcome> {
    const nonceHash = await sha256Hex(nonce);
    const pending = await this.state.storage.get<Pending>("pending");
    if (pending) {
      if (!constantTimeEqual(pending.nonceHash, nonceHash)) return { status: 403, body: { error: "forbidden" } };
      let key: Awaited<ReturnType<typeof openKey>>;
      try {
        key = await openKey(nonce, pending.sealedKey);
      } catch {
        return { status: 503, body: { error: "data_unavailable" } };
      }
      if (await this.replaced(pending.subscription, await sha256Hex(key))) return { status: 410, body: { error: "already_claimed" } };
      if (!pending.settled) return this.settle(pending, key);
      return { status: 200, body: { key, plan: pending.plan } };
    }
    if (await this.state.storage.get<boolean>("claimed")) return { status: 410, body: { error: "already_claimed" } };
    const registered = await this.state.storage.get<string>("registered");
    if (!registered || !constantTimeEqual(registered, nonceHash)) return { status: 403, body: { error: "forbidden" } };
    let session: Awaited<ReturnType<typeof retrieveSession>>;
    try {
      session = await retrieveSession(this.env, sessionId);
    } catch (error) {
      if (error instanceof StripeError && error.status === 404) return { status: 404, body: { error: "unknown_session" } };
      return { status: 503, body: { error: "data_unavailable" } };
    }
    if (!constantTimeEqual(session.metadata?.claim_hash ?? "", nonceHash)) return { status: 403, body: { error: "forbidden" } };
    if (session.status !== "complete" || !PAID.includes(session.payment_status ?? "")) {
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
    const key = newKey();
    const uid = session.metadata?.uid;
    const issued: Pending = {
      sealedKey: await sealKey(nonce, key),
      plan: tier,
      nonceHash,
      customer: session.customer,
      subscription: subscription.id,
      ...(typeof uid === "string" && uid.length > 0 && uid.length <= 128 ? { uid } : {}),
      settled: false,
    };
    await this.state.storage.put("pending", issued);
    await this.state.storage.put("claimed", true);
    await this.state.storage.setAlarm(Date.now() + PENDING_TTL_MS);
    return this.settle(issued, key);
  }

  private async recover(sessionId: string, uid: string): Promise<Outcome<{ key: string }> | null> {
    const order = await paidOrder(this.env, sessionId, uid);
    if (order === null) return null;
    const existing = await callSync(this.env.CLAIM, order.subscription);
    if (existing !== null && (existing.uid !== uid || existing.status === "revoked")) return null;
    await this.state.storage.put("claimed", true);
    await this.state.storage.delete("pending");
    const key = newKey();
    const hash = await sha256Hex(key);
    const issue = held(key, hash, order, uid);
    if (existing === null) {
      const record = await callSync(this.env.CLAIM, order.subscription, issue);
      if (record === null || record.status === "revoked") return refuse(503, "data_unavailable");
    } else {
      const rotated = await callKeyOp(this.env.CLAIM, order.subscription, {
        type: "rotate",
        uid,
        hash,
        hint: key.slice(-4),
        created: issue.record.created,
      });
      if (!rotated.ok) return rotated;
    }
    const attached = await callAccountOp(this.env.CLAIM, uid, { op: "attach", hash, checkout: sessionId });
    if (!attached.ok) {
      await callKeyOp(this.env.CLAIM, order.subscription, { type: "close", uid });
      return attached;
    }
    return { ok: true, key };
  }

  private async replaced(subscription: string, hash: string): Promise<boolean> {
    const current = await this.env.KEYS.get(`sub:${subscription}`);
    if (current === null || current === hash) return false;
    return (await getRecord(this.env, hash))?.status === "revoked";
  }

  private async settle(pending: Pending, key: string): Promise<ClaimOutcome> {
    const hash = await sha256Hex(key);
    const issue = held(key, hash, pending, pending.uid);
    const record = await callSync(this.env.CLAIM, pending.subscription, issue).catch(() => null);
    if (!record) return { status: 503, body: { error: "data_unavailable" } };
    if (pending.uid) await callAccountOp(this.env.CLAIM, pending.uid, { op: "attach", hash });
    await this.state.storage.put("pending", { ...pending, plan: record.plan, settled: true });
    return { status: 200, body: { key, plan: record.plan } };
  }
}

export async function callClaim(ns: DurableObjectNamespace, sessionId: string, nonce: string): Promise<Response> {
  const stub = ns.get(ns.idFromName(sessionId));
  return stub.fetch("https://claim.internal/", { method: "POST", body: JSON.stringify({ sessionId, nonce }) });
}

export async function callRecover(ns: DurableObjectNamespace, sessionId: string, uid: string): Promise<Outcome<{ key: string }> | null> {
  const stub = ns.get(ns.idFromName(sessionId));
  const res = await stub.fetch("https://claim.internal/recover", { method: "POST", body: JSON.stringify({ sessionId, uid }) });
  return (await res.json()) as Outcome<{ key: string }> | null;
}

export async function callKeyOp(ns: DurableObjectNamespace, subscription: string, op: KeyOp): Promise<KeyResult> {
  const stub = ns.get(ns.idFromName(`sub:${subscription}`));
  const res = await stub.fetch("https://claim.internal/key", { method: "POST", body: JSON.stringify({ subscription, op }) });
  return (await res.json()) as KeyResult;
}

export async function callTrialKeyOp(ns: DurableObjectNamespace, uid: string, op: KeyOp): Promise<KeyResult> {
  const stub = ns.get(ns.idFromName(`acct:${uid}`));
  const res = await stub.fetch("https://claim.internal/trial-key", { method: "POST", body: JSON.stringify({ op }) });
  return (await res.json()) as KeyResult;
}

export async function callAccountOp(ns: DurableObjectNamespace, uid: string, call: AccountCall): Promise<Outcome<{ account: AccountRecord }>> {
  const stub = ns.get(ns.idFromName(`acct:${uid}`));
  const res = await stub.fetch("https://claim.internal/account", { method: "POST", body: JSON.stringify(call) });
  return (await res.json()) as Outcome<{ account: AccountRecord }>;
}

export async function callLock(ns: DurableObjectNamespace, name: string): Promise<boolean> {
  const stub = ns.get(ns.idFromName(name));
  const res = await stub.fetch("https://claim.internal/lock", { method: "POST" });
  return ((await res.json()) as { locked: boolean }).locked;
}

export async function callUnlock(ns: DurableObjectNamespace, name: string): Promise<void> {
  const stub = ns.get(ns.idFromName(name));
  await stub.fetch("https://claim.internal/unlock", { method: "POST" });
}

export async function callRegister(ns: DurableObjectNamespace, sessionId: string, claimHash: string): Promise<Response> {
  const stub = ns.get(ns.idFromName(sessionId));
  return stub.fetch("https://claim.internal/register", { method: "POST", body: JSON.stringify({ claimHash }) });
}

export async function callSync(ns: DurableObjectNamespace, subscription: string, issue?: Held): Promise<KeyRecord | null> {
  const stub = ns.get(ns.idFromName(`sub:${subscription}`));
  const res = await stub.fetch("https://claim.internal/sync", { method: "POST", body: JSON.stringify({ subscription, issue }) });
  if (!res.ok) throw new Error("subscription sync failed");
  return (await res.json()) as KeyRecord | null;
}
