import { normaliseEmail } from "./accounts";
import type { Env } from "./env";
import { limitFor, retryOnce, sha256Hex, TIERS, type KeyPlan, type KeyRecord, type Tier } from "./keys";

export interface Grant {
  plan: Tier;
  until: number | null;
}

export interface Access {
  blocked?: boolean;
  limit?: number;
  grant?: Grant;
}

export interface Entitlement {
  allowed: boolean;
  plan: KeyPlan;
  limit: number;
  lifetime: boolean;
  grant: Grant | null;
}

export interface EmailGrant extends Grant {
  email: string;
}

export type GrantCall =
  | { op: "save"; name: string; grant: EmailGrant }
  | { op: "drop"; name: string }
  | { op: "take" | "settle"; name: string; uid: string };

interface WaitingGrant extends Grant {
  taker?: string;
}

const CACHE_S = 60;
const MIN_KV_LIFE_S = 120;

export function ownerOf(record: KeyRecord): string {
  return record.uid || record.stripeSubscription;
}

export type AccessPatch = { [K in keyof Access]: Access[K] | null };

export async function cachedAccess(env: Env, owner: string): Promise<Access> {
  if (!owner) return {};
  return (await env.KEYS.get<Access>(`access:${owner}`, { type: "json", cacheTtl: CACHE_S })) ?? {};
}

export async function accessOperation(env: Env, storage: DurableObjectStorage, owner: string, patch: AccessPatch): Promise<Access> {
  const current = (await storage.get<Access>("access")) ?? {};
  if (Object.keys(patch).length === 0) return current;
  const merged = Object.entries({ ...current, ...patch }).filter(([, value]) => value !== null && value !== undefined && value !== false);
  const next = Object.fromEntries(merged) as Access;
  const name = `access:${owner}`;
  await retryOnce(() => (merged.length === 0 ? env.KEYS.delete(name) : env.KEYS.put(name, JSON.stringify(next))));
  await storage.put("access", next);
  return next;
}

export async function callAccess(env: Env, owner: string, patch: AccessPatch = {}): Promise<Access> {
  if (!owner) return {};
  const stub = env.CLAIM.get(env.CLAIM.idFromName(`access:${owner}`));
  const res = await stub.fetch("https://claim.internal/access", { method: "POST", body: JSON.stringify({ owner, patch }) });
  if (!res.ok) throw new Error("access not saved");
  return (await res.json()) as Access;
}

export function liveGrant(access: Access, nowMs: number): Grant | null {
  const { grant } = access;
  return grant && (grant.until === null || grant.until * 1000 > nowMs) ? grant : null;
}

export function entitlement(env: Env, record: KeyRecord, access: Access, nowMs: number): Entitlement {
  const granted = liveGrant(access, nowMs);
  const own = record.status === "active" && record.plan !== "trial" ? limitFor(env, record.plan) : 0;
  const grant = granted !== null && limitFor(env, granted.plan) > own ? granted : null;
  const plan = grant?.plan ?? record.plan;
  return {
    allowed: !access.blocked && record.status !== "revoked" && (record.status === "active" || grant !== null),
    plan,
    limit: access.limit ?? limitFor(env, plan),
    lifetime: plan === "trial",
    grant,
  };
}

async function emailGrantKey(email: string): Promise<string> {
  return `grant:${await sha256Hex(normaliseEmail(email))}`;
}

export async function grantOperation(env: Env, storage: DurableObjectStorage, call: GrantCall): Promise<Grant | null> {
  const { name } = call;
  if (call.op === "save") {
    const { plan, until } = call.grant;
    const options = until === null ? {} : { expiration: Math.max(until, Math.floor(Date.now() / 1000) + MIN_KV_LIFE_S) };
    await retryOnce(() => env.KEYS.put(name, JSON.stringify(call.grant), options));
    await storage.put("grant", { plan, until } satisfies WaitingGrant);
    return null;
  }
  const waiting = await storage.get<WaitingGrant>("grant");
  if (call.op === "take" && waiting) {
    if (waiting.taker && waiting.taker !== call.uid) return null;
    await storage.put("grant", { ...waiting, taker: call.uid });
    return { plan: waiting.plan, until: waiting.until };
  }
  if (call.op === "settle" && waiting?.taker !== call.uid) return null;
  await storage.delete("grant");
  await retryOnce(() => env.KEYS.delete(name));
  return null;
}

async function callGrant(env: Env, call: GrantCall): Promise<Grant | null> {
  const stub = env.CLAIM.get(env.CLAIM.idFromName(call.name));
  const res = await stub.fetch("https://claim.internal/grant", { method: "POST", body: JSON.stringify(call) });
  if (!res.ok) throw new Error("grant not saved");
  return (await res.json()) as Grant | null;
}

export async function grantEmail(env: Env, email: string, grant: Grant | null): Promise<void> {
  const name = await emailGrantKey(email);
  await callGrant(env, grant === null ? { op: "drop", name } : { op: "save", name, grant: { ...grant, email } });
}

function endOf({ until }: Grant): number {
  return until ?? Number.POSITIVE_INFINITY;
}

export function pickGrant(current: Access, offered: Grant | undefined, nowMs: number): Grant | null {
  const held = liveGrant(current, nowMs);
  const fresh = liveGrant({ grant: offered }, nowMs);
  if (held === null || fresh === null) return held ?? fresh;
  const covers = TIERS.indexOf(fresh.plan) >= TIERS.indexOf(held.plan) && endOf(fresh) >= endOf(held);
  return covers ? fresh : held;
}

export async function accessFor(env: Env, uid: string, email: string, nowMs: number): Promise<Access> {
  const name = await emailGrantKey(email);
  if ((await env.KEYS.get(name)) === null) return callAccess(env, uid);
  const waiting = await callGrant(env, { op: "take", name, uid });
  const current = await callAccess(env, uid);
  if (waiting === null) return current;
  const next = await callAccess(env, uid, { grant: pickGrant(current, waiting, nowMs) });
  await callGrant(env, { op: "settle", name, uid });
  return next;
}
