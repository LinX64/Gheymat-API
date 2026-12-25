import { normaliseEmail } from "./accounts";
import type { Env } from "./env";
import { limitFor, sha256Hex, type KeyPlan, type KeyRecord, type Tier } from "./keys";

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

const CACHE_S = 60;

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
  await storage.put("access", next);
  if (merged.length === 0) await env.KEYS.delete(`access:${owner}`);
  else await env.KEYS.put(`access:${owner}`, JSON.stringify(next));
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

export async function grantEmail(env: Env, email: string, grant: Grant | null): Promise<void> {
  const name = await emailGrantKey(email);
  if (grant === null) return env.KEYS.delete(name);
  await env.KEYS.put(name, JSON.stringify({ ...grant, email } satisfies EmailGrant));
}

export async function accessFor(env: Env, uid: string, email: string): Promise<Access> {
  const name = await emailGrantKey(email);
  const waiting = await env.KEYS.get<EmailGrant>(name, { type: "json" });
  if (waiting === null) return callAccess(env, uid);
  const next = await callAccess(env, uid, { grant: { plan: waiting.plan, until: waiting.until } });
  await env.KEYS.delete(name);
  return next;
}
