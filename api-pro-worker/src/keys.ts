import { bytesToHex } from "@noble/hashes/utils.js";
import { encodeBase64Url } from "./b64";
import type { Env } from "./env";

export const TIERS = ["starter", "pro", "business"] as const;
export type Tier = (typeof TIERS)[number];
export type KeyPlan = Tier | "trial";

export type KeyStatus = "active" | "disabled" | "revoked";

export interface KeyRecord {
  plan: KeyPlan;
  status: KeyStatus;
  stripeCustomer: string;
  stripeSubscription: string;
  created: number;
  meter?: string;
  hint?: string;
  ips?: string[];
  uid?: string;
  periodEnd?: number;
  cancelAtPeriodEnd?: boolean;
}

const DEFAULT_LIMITS: Record<Tier, number> = { starter: 1000, pro: 10000, business: 100000 };
export const TRIAL_LIMIT = 5;
const KEY_PREFIX = "gdk_";
export const KEY_FORMAT = /^gdk_[A-Za-z0-9_-]{43}$/;
const ACTIVE_STATUSES = ["active", "trialing"];
const TERMINAL_STATUSES = ["canceled", "incomplete_expired"];

export function isTier(value: unknown): value is Tier {
  return typeof value === "string" && (TIERS as readonly string[]).includes(value);
}

export function isKeyPlan(value: unknown): value is KeyPlan {
  return value === "trial" || isTier(value);
}

export function newKey(): string {
  return KEY_PREFIX + encodeBase64Url(crypto.getRandomValues(new Uint8Array(32)));
}

export function newMeter(): string {
  return `m_${bytesToHex(crypto.getRandomValues(new Uint8Array(16)))}`;
}

export async function sha256Hex(value: string): Promise<string> {
  return bytesToHex(new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(value))));
}

export function limitFor(env: Env, plan: KeyPlan): number {
  if (plan === "trial") return TRIAL_LIMIT;
  const raw = { starter: env.LIMIT_STARTER, pro: env.LIMIT_PRO, business: env.LIMIT_BUSINESS }[plan];
  const parsed = Number.parseInt(raw ?? "", 10);
  return Number.isInteger(parsed) && parsed > 0 ? parsed : DEFAULT_LIMITS[plan];
}

export function meterOf(hash: string, record: KeyRecord): string {
  return record.meter ?? hash;
}

export function utcDay(nowMs: number): string {
  return new Date(nowMs).toISOString().slice(0, 10);
}

export function nextUtcMidnight(nowMs: number): number {
  const d = new Date(nowMs);
  return Math.floor(Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate() + 1) / 1000);
}

export function bearer(request: Request): string | null {
  const header = request.headers.get("authorization");
  if (!header) return null;
  const match = /^Bearer\s+(\S+)$/i.exec(header.trim());
  return match ? match[1] : null;
}

export type KeyLookup =
  | { ok: true; hash: string; record: KeyRecord }
  | { ok: false; status: number; error: "missing_key" | "invalid_key" | "disabled_key" };

export async function lookupKey(request: Request, env: Env): Promise<KeyLookup> {
  const presented = bearer(request);
  if (presented === null) return { ok: false, status: 401, error: "missing_key" };
  if (!KEY_FORMAT.test(presented)) {
    return { ok: false, status: 401, error: "invalid_key" };
  }
  const hash = await sha256Hex(presented);
  const record = await env.KEYS.get<KeyRecord>(`key:${hash}`, { type: "json", cacheTtl: 60 });
  if (!record || !isKeyPlan(record.plan)) return { ok: false, status: 401, error: "invalid_key" };
  if (record.status !== "active") return { ok: false, status: 403, error: "disabled_key" };
  return { ok: true, hash, record };
}

export function keyStatusFor(stripeStatus: string): KeyStatus {
  if (TERMINAL_STATUSES.includes(stripeStatus)) return "revoked";
  return ACTIVE_STATUSES.includes(stripeStatus) ? "active" : "disabled";
}

export function nextStatus(current: KeyStatus, wanted: KeyStatus): KeyStatus {
  return current === "revoked" ? "revoked" : wanted;
}

export async function getRecord(env: Env, hash: string): Promise<KeyRecord | null> {
  return env.KEYS.get<KeyRecord>(`key:${hash}`, { type: "json" });
}

export async function putRecord(env: Env, hash: string, record: KeyRecord): Promise<void> {
  await env.KEYS.put(`key:${hash}`, JSON.stringify(record));
}
