import { type Access, type AccessPatch, callAccess, type EmailGrant, entitlement, type Grant, grantEmail, liveGrant, ownerOf } from "./access";
import { closeUser, runKeyOp } from "./account";
import { callAccountOp } from "./claim";
import { callUsage, type Usage } from "./daily";
import type { Env } from "./env";
import { canonicalIps } from "./ip";
import { getRecord, isTier, meterOf, newKey, refuse, sha256Hex, utcDay, type KeyRecord, type Outcome } from "./keys";
import { listSubscriptions, type ListedSubscription } from "./stripe";
import { turnTwoStepOff } from "./two-step";

const MAX_CUSTOMERS = 250;
const MAX_LIMIT = 1_000_000;
const MAX_UNTIL = Date.UTC(2100, 0, 1) / 1000;
const PAYING = ["active", "trialing"];
const EMAIL = /^[^\s@]{1,64}@[^\s@]+\.[^\s@]+$/;
const ID = /^[A-Za-z0-9_-]{1,128}$/;

export type CustomerStatus = "active" | "free" | "ending" | "late" | "ended" | "blocked" | "nokey" | "waiting";

export interface Customer {
  id: string;
  uid: string | null;
  email: string | null;
  plan: string | null;
  status: CustomerStatus;
  hint: string | null;
  created: number | null;
  periodEnd: number | null;
  freeUntil: number | null;
  free: boolean;
  customLimit: boolean;
  limit: number | null;
  lifetime: boolean;
  ips: string[];
  stripeCustomer: string | null;
  usage: Usage | null;
}

interface Found {
  id: string;
  uid: string | null;
  email: string | null;
  hash: string | null;
  record: KeyRecord | null;
  subscription: ListedSubscription | null;
}

export type AdminAction =
  | { type: "free"; plan: string; until: number | null }
  | { type: "endFree" }
  | { type: "limit"; limit: number | null }
  | { type: "ips"; ips: string[] }
  | { type: "replaceKey" }
  | { type: "block" }
  | { type: "unblock" }
  | { type: "delete" };

function statusOf(found: Found, access: Access, granted: Grant | null): CustomerStatus {
  const { record, subscription } = found;
  if (access.blocked) return "blocked";
  if (record === null || record.status === "revoked") {
    if (granted) return "free";
    return record === null && PAYING.includes(subscription?.status ?? "") ? "nokey" : "ended";
  }
  if (record.status === "disabled") return "late";
  if (record.plan === "trial") return granted ? "free" : "active";
  return record.cancelAtPeriodEnd ? "ending" : "active";
}

async function present(env: Env, nowMs: number, found: Found): Promise<Customer> {
  const { id, uid, email, hash, record, subscription } = found;
  const access = await callAccess(env, id);
  const usable = uid !== null || (record !== null && record.status !== "revoked");
  const granted = usable ? liveGrant(access, nowMs) : null;
  const right = record === null ? null : entitlement(env, record, access, nowMs);
  return {
    id,
    uid,
    email,
    plan: right?.plan ?? granted?.plan ?? null,
    status: statusOf(found, access, granted),
    hint: record?.hint || null,
    created: record?.created ?? subscription?.created ?? null,
    periodEnd: record?.periodEnd ?? null,
    freeUntil: granted?.until ?? null,
    free: granted !== null,
    customLimit: access.limit !== undefined,
    limit: right?.limit ?? null,
    lifetime: right?.lifetime ?? false,
    ips: record?.ips ?? [],
    stripeCustomer: record?.stripeCustomer || subscription?.customer || null,
    usage: hash === null || record === null ? null : await callUsage(env.DAILY, meterOf(hash, record), utcDay(nowMs)),
  };
}

async function names(env: Env, prefix: string): Promise<string[]> {
  const found: string[] = [];
  let cursor: string | undefined;
  do {
    const page: KVNamespaceListResult<{ status?: string }> = await env.KEYS.list<{ status?: string }>({ prefix, cursor });
    found.push(...page.keys.filter(({ metadata }) => metadata?.status !== "revoked").map(({ name }) => name.slice(prefix.length)));
    cursor = page.list_complete ? undefined : page.cursor;
  } while (cursor);
  return found;
}

function better(next: Found, old: Found | undefined): boolean {
  if (old === undefined) return true;
  const rank = ({ record, subscription }: Found) => {
    if (record === null) return PAYING.includes(subscription?.status ?? "") ? 3 : 0;
    if (record.status === "revoked") return 1;
    return record.plan === "trial" ? 2 : 4;
  };
  return rank(next) !== rank(old) ? rank(next) > rank(old) : (next.record?.created ?? 0) > (old.record?.created ?? 0);
}

async function fromSubscription(env: Env, subscription: ListedSubscription): Promise<Found | null> {
  const hash = await env.KEYS.get(`sub:${subscription.id}`);
  const record = hash === null ? null : await getRecord(env, hash);
  if (record === null && !PAYING.includes(subscription.status)) return null;
  const uid = record?.uid ?? subscription.uid;
  return { id: uid ?? subscription.id, uid, email: subscription.email, hash, record, subscription };
}

async function collect(env: Env): Promise<{ found: Found[]; more: boolean }> {
  const [{ subscriptions, more }, hashes, owners] = await Promise.all([listSubscriptions(env), names(env, "key:"), names(env, "access:")]);
  const people = new Map<string, Found>();
  const add = (found: Found | null) => {
    if (found === null) return;
    const old = people.get(found.id);
    if (better(found, old)) people.set(found.id, { ...found, email: found.email ?? old?.email ?? null });
  };
  for (const found of await Promise.all(subscriptions.map((one) => fromSubscription(env, one)))) add(found);
  const records = await Promise.all(hashes.map(async (hash) => ({ hash, record: await getRecord(env, hash) })));
  for (const { hash, record } of records) {
    if (record === null || record.status === "revoked") continue;
    const id = ownerOf(record);
    if (id) add({ id, uid: record.uid ?? null, email: null, hash, record, subscription: null });
  }
  for (const id of owners) {
    if (!people.has(id)) people.set(id, { id, uid: id.startsWith("sub_") ? null : id, email: null, hash: null, record: null, subscription: null });
  }
  return { found: [...people.values()], more };
}

function waitingCustomer(name: string, grant: EmailGrant): Customer {
  const nothing = { uid: null, hint: null, created: null, periodEnd: null, customLimit: false, limit: null, lifetime: false, stripeCustomer: null, usage: null };
  return { ...nothing, id: `grant_${name}`, email: grant.email, plan: grant.plan, status: "waiting", free: true, freeUntil: grant.until, ips: [] };
}

export async function listCustomers(env: Env, nowMs: number): Promise<{ customers: Customer[]; truncated: boolean }> {
  const [{ found, more }, grants] = await Promise.all([collect(env), names(env, "grant:")]);
  found.sort((a, b) => (b.record?.created ?? 0) - (a.record?.created ?? 0));
  const customers = await Promise.all(found.slice(0, MAX_CUSTOMERS).map((one) => present(env, nowMs, one)));
  const waiting = await Promise.all(
    grants.slice(0, MAX_CUSTOMERS).map(async (name) => {
      const grant = await env.KEYS.get<EmailGrant>(`grant:${name}`, { type: "json" });
      return grant === null || liveGrant({ grant }, nowMs) === null ? [] : [waitingCustomer(name, grant)];
    }),
  );
  return { customers: [...waiting.flat(), ...customers], truncated: more || found.length > MAX_CUSTOMERS || grants.length > MAX_CUSTOMERS };
}

async function currentRecord(env: Env, id: string): Promise<KeyRecord | null> {
  let hash: string | null;
  if (id.startsWith("sub_")) hash = await env.KEYS.get(`sub:${id}`);
  else {
    const read = await callAccountOp(env.CLAIM, id, { op: "get" });
    if (!read.ok) throw new Error("account unavailable");
    hash = read.account.keyHash;
  }
  const record = hash === null ? null : await getRecord(env, hash);
  if (record === null || !record.stripeSubscription || id.startsWith("sub_")) return record;
  const mapped = await env.KEYS.get(`sub:${record.stripeSubscription}`);
  const reissued = mapped === null || mapped === hash ? null : await getRecord(env, mapped);
  return reissued?.uid === id ? reissued : record;
}

function validGrant(plan: unknown, until: unknown, nowMs: number): Grant | null {
  if (!isTier(plan)) return null;
  if (until === null) return { plan, until };
  return typeof until === "number" && Number.isInteger(until) && until * 1000 > nowMs && until <= MAX_UNTIL ? { plan, until } : null;
}

export async function giveByEmail(env: Env, nowMs: number, email: string, plan: string, until: number | null): Promise<Outcome<object>> {
  const grant = validGrant(plan, until, nowMs);
  if (grant === null || email.length > 254 || !EMAIL.test(email)) return refuse(400, "bad_request");
  await grantEmail(env, email, grant);
  return { ok: true };
}

export async function cancelByEmail(env: Env, email: string): Promise<Outcome<object>> {
  if (email.length > 254 || !EMAIL.test(email)) return refuse(400, "bad_request");
  await grantEmail(env, email, null);
  return { ok: true };
}

export async function twoStepOff(env: Env, uid: string, email: string): Promise<Outcome<object>> {
  if (!ID.test(uid) || uid.startsWith("sub_") || uid.startsWith("grant_") || email.length > 254 || !EMAIL.test(email.trim())) return refuse(400, "bad_request");
  return turnTwoStepOff(env, uid, email);
}

async function changeKey(env: Env, nowMs: number, id: string, action: Extract<AdminAction, { type: "ips" | "replaceKey" }>): Promise<Outcome<object>> {
  const record = await currentRecord(env, id);
  if (record === null || record.status === "revoked") return refuse(409, "no_key");
  if (record.uid !== id) return refuse(409, "not_linked");
  if (action.type === "ips") {
    const ips = canonicalIps(action.ips);
    if (ips === null) return refuse(400, "bad_request");
    const saved = await runKeyOp(env, id, record, { type: "ips", uid: id, ips });
    return saved.ok ? { ok: true } : saved;
  }
  const hash = await sha256Hex(newKey());
  const replaced = await runKeyOp(env, id, record, { type: "rotate", uid: id, hash, hint: "", created: Math.floor(nowMs / 1000) });
  return replaced.ok ? { ok: true } : replaced;
}

function accessPatch(action: AdminAction, nowMs: number): AccessPatch | null {
  if (action.type === "free") {
    const grant = validGrant(action.plan, action.until, nowMs);
    return grant && { grant };
  }
  if (action.type === "endFree") return { grant: null };
  if (action.type === "block") return { blocked: true };
  if (action.type === "unblock") return { blocked: null };
  if (action.type !== "limit") return null;
  const { limit } = action;
  return limit === null || (Number.isInteger(limit) && limit >= 1 && limit <= MAX_LIMIT) ? { limit } : null;
}

async function accessOwner(env: Env, id: string): Promise<string | null> {
  if (!id.startsWith("sub_")) return id;
  const record = await currentRecord(env, id);
  return record?.uid ?? (record === null || record.status === "revoked" ? null : id);
}

export async function changeCustomer(env: Env, nowMs: number, id: string, action: AdminAction): Promise<Outcome<object>> {
  if (!ID.test(id) || id.startsWith("grant_")) return refuse(400, "bad_request");
  if (action.type === "ips" || action.type === "replaceKey") return changeKey(env, nowMs, id, action);
  if (action.type === "delete") return id.startsWith("sub_") ? refuse(409, "not_linked") : closeUser(env, id);
  const patch = accessPatch(action, nowMs);
  if (patch === null) return refuse(400, "bad_request");
  const owner = await accessOwner(env, id);
  if (owner === null && Object.values(patch).some((value) => value !== null)) return refuse(409, "no_key");
  await callAccess(env, owner ?? id, patch);
  return { ok: true };
}
