import { type Access, accessFor, callAccess, entitlement, type Entitlement, liveGrant, pickGrant } from "./access";
import { normaliseEmail, type AccountRecord } from "./accounts";
import { callAccountOp, callKeyOp, callRecover, callTrialKeyOp, paidOrder } from "./claim";
import type { Deps, Env } from "./env";
import { KeyUnavailable, verifyIdToken, type VerifiedUser } from "./firebase";
import { fail, json, readCapped } from "./http";
import { canonicalIps, ipBucket } from "./ip";
import { bearer, getRecord, KEY_FORMAT, meterOf, newKey, newMeter, nextUtcMidnight, refuse, sha256Hex, TRIAL_LIMIT, utcDay, type KeyOp, type KeyRecord, type KeyStatus, type Outcome } from "./keys";
import { callUsage } from "./daily";
import { callLimiter } from "./limiter";
import { createPortalSession, retrieveCustomerEmail, standingOrder } from "./stripe";
import { handleTwoStep, twoStepGate } from "./two-step";

const MAX_ACCOUNT_BODY = 4096;
const CHANGE_LIMIT = 30;
const CHANGE_WINDOW_MS = 10 * 60 * 1000;
const RECENT_SIGN_IN_S = 240;
const ORDER_LOOKUP_LIMIT = 30;
const ORDER_LOOKUP_TIMEOUT_MS = 2000;
const PLAN_STATUS: Record<KeyStatus, string> = { active: "active", disabled: "past_due", revoked: "canceled" };

export function accountCors(origin: string): Record<string, string> {
  return {
    "access-control-allow-origin": origin,
    "access-control-allow-methods": "GET, POST, PUT, DELETE, OPTIONS",
    "access-control-allow-headers": "authorization, content-type, x-gheymat-proof",
    "access-control-max-age": "600",
    vary: "origin",
  };
}

function seconds(ms: number): number {
  return Math.floor(ms / 1000);
}

function iso(value: number | undefined): string | null {
  return value === undefined ? null : new Date(value * 1000).toISOString();
}

export async function signedIn(
  request: Request,
  env: Env,
  deps: Deps,
  cors: Record<string, string>,
  allowUnverified = false,
): Promise<VerifiedUser | Response> {
  const token = bearer(request);
  if (token === null) return fail(401, "invalid_token", cors);
  let user: VerifiedUser | null;
  try {
    user = await verifyIdToken(token, env.FIREBASE_PROJECT, deps.keys, deps.now());
  } catch (error) {
    if (error instanceof KeyUnavailable) return fail(503, "data_unavailable", cors);
    throw error;
  }
  if (user === null) return fail(401, "invalid_token", cors);
  if (!user.emailVerified && !allowUnverified) return fail(403, "email_not_verified", cors);
  return user;
}

async function readAccount(env: Env, uid: string): Promise<AccountRecord> {
  const result = await callAccountOp(env.CLAIM, uid, { op: "get" });
  if (!result.ok) throw new Error("account unavailable");
  return result.account;
}

async function currentRecord(env: Env, account: AccountRecord): Promise<KeyRecord | null> {
  return account.keyHash === null ? null : getRecord(env, account.keyHash);
}

function isPaid(record: KeyRecord | null): boolean {
  return record !== null && record.plan !== "trial" && record.status !== "revoked";
}

export async function hasPaidKey(env: Env, uid: string): Promise<boolean> {
  return isPaid(await currentRecord(env, await readAccount(env, uid)));
}

async function canRecover(env: Env, uid: string, account: AccountRecord, record: KeyRecord | null): Promise<boolean> {
  if (!account.checkout || isPaid(record)) return false;
  const hit = await callLimiter(env.LIMITER, `paid-order:${uid}`, "hit", ORDER_LOOKUP_LIMIT, CHANGE_WINDOW_MS);
  if (!hit.ok) return false;
  const order = await paidOrder(env, account.checkout, uid, ORDER_LOOKUP_TIMEOUT_MS);
  if (order === null) return false;
  const hash = await env.KEYS.get(`sub:${order.subscription}`);
  const issued = hash === null ? null : await getRecord(env, hash);
  return issued === null || (issued.uid === uid && issued.status !== "revoked");
}

function planView(record: KeyRecord, access: Access, right: Entitlement) {
  const ending = record.cancelAtPeriodEnd === true || record.status === "revoked";
  const renewsAt = ending || record.status === "disabled" ? null : iso(record.periodEnd);
  const freeUntil = right.grant && renewsAt === null ? iso(right.grant.until ?? undefined) : null;
  return {
    tier: right.plan,
    status: access.blocked ? "blocked" : right.grant ? "active" : PLAN_STATUS[record.status],
    renewsAt,
    endsAt: right.grant ? freeUntil : ending ? iso(record.periodEnd) : null,
  };
}

async function accountView(env: Env, deps: Deps, user: VerifiedUser, ip: string | null, account: AccountRecord, stored: KeyRecord | null, twoStep: boolean) {
  const access = await accessFor(env, user.uid, user.email, deps.now());
  const free = liveGrant(access, deps.now()) !== null;
  const record = free && stored?.status === "revoked" ? null : stored;
  const right = record === null ? null : entitlement(env, record, access, deps.now());
  const day = utcDay(deps.now());
  const usage =
    account.keyHash !== null && record !== null ? await callUsage(env.DAILY, meterOf(account.keyHash, record), day) : null;
  const trial = account.trialMeter === null ? null : await callUsage(env.DAILY, account.trialMeter, day);
  const trialLimit = right?.lifetime ? right.limit : TRIAL_LIMIT;
  return {
    email: user.email,
    plan: record === null || right === null ? null : planView(record, access, right),
    key: record === null ? null : { hint: record.hint ?? null, created: iso(record.created) },
    usage:
      usage === null || right === null
        ? null
        : {
            today: usage.today,
            limit: right.limit,
            resetsAt: right.lifetime ? null : iso(nextUtcMidnight(deps.now())),
            total: usage.total,
            since: usage.since,
            days: usage.days,
          },
    trial: {
      limit: trialLimit,
      used: Math.min(trial?.total ?? 0, trialLimit),
      available: !access.blocked && (free ? record === null : account.trialMeter === null && account.keyHash === null),
    },
    ips: record?.ips ?? [],
    yourIp: ip,
    canManageBilling: Boolean(record?.stripeCustomer),
    paidOrder: await canRecover(env, user.uid, account, record).catch(() => false),
    blocked: Boolean(access.blocked),
    twoStep: twoStep || (env.TWO_STEP === "on" && stored !== null ? false : null),
  };
}

async function jsonBody(request: Request, cors: Record<string, string>): Promise<Record<string, unknown> | Response> {
  const raw = await readCapped(request, MAX_ACCOUNT_BODY);
  if (raw === null) return fail(413, "payload_too_large", cors);
  try {
    const body: unknown = JSON.parse(raw);
    if (typeof body === "object" && body !== null && !Array.isArray(body)) return body as Record<string, unknown>;
  } catch {
    return fail(400, "bad_request", cors);
  }
  return fail(400, "bad_request", cors);
}

async function createTrial(env: Env, deps: Deps, user: VerifiedUser, cors: Record<string, string>): Promise<Response> {
  const access = await accessFor(env, user.uid, user.email, deps.now());
  if (access.blocked) return fail(403, "disabled_key", cors);
  const key = newKey();
  const hash = await sha256Hex(key);
  const meter = newMeter();
  const result = await callAccountOp(env.CLAIM, user.uid, {
    op: "trial",
    email: normaliseEmail(user.email),
    hash,
    meter,
    free: liveGrant(access, deps.now()) !== null,
    record: {
      plan: "trial",
      status: "active",
      stripeCustomer: "",
      stripeSubscription: "",
      created: seconds(deps.now()),
      meter,
      hint: key.slice(-4),
      ips: [],
      uid: user.uid,
    },
  });
  if (!result.ok) return fail(result.status, result.error, cors);
  return json(201, { key }, cors);
}

export async function runKeyOp(env: Env, uid: string, record: KeyRecord | null, op: KeyOp) {
  return record?.stripeSubscription ? callKeyOp(env.CLAIM, record.stripeSubscription, op) : callTrialKeyOp(env.CLAIM, uid, op);
}

async function rotateKey(env: Env, deps: Deps, user: VerifiedUser, cors: Record<string, string>): Promise<Response> {
  const account = await readAccount(env, user.uid);
  const current = await currentRecord(env, account);
  if (account.checkout && !isPaid(current)) {
    const recovered = await callRecover(env.CLAIM, account.checkout, user.uid);
    if (recovered !== null) return recovered.ok ? json(200, { key: recovered.key }, cors) : fail(recovered.status, recovered.error, cors);
  }
  if (current === null) return fail(409, "no_key", cors);
  const key = newKey();
  const hash = await sha256Hex(key);
  const result = await runKeyOp(env, user.uid, current, { type: "rotate", uid: user.uid, hash, hint: key.slice(-4), created: seconds(deps.now()) });
  if (!result.ok) return fail(result.status, result.error, cors);
  return json(200, { key }, cors);
}

async function linkKey(request: Request, env: Env, deps: Deps, user: VerifiedUser, ip: string | null, cors: Record<string, string>, twoStep: boolean): Promise<Response> {
  const body = await jsonBody(request, cors);
  if (body instanceof Response) return body;
  const presented = body.key;
  if (typeof presented !== "string" || !KEY_FORMAT.test(presented)) return fail(400, "invalid_key", cors);
  const hash = await sha256Hex(presented);
  const account = await readAccount(env, user.uid);
  const current = account.keyHash === null || account.keyHash === hash ? null : await getRecord(env, account.keyHash);
  if (current !== null && current.plan !== "trial" && current.status !== "revoked") return fail(409, "already_linked", cors);
  const record = await getRecord(env, hash);
  if (record === null) return fail(400, "invalid_key", cors);
  if (record.uid !== undefined && record.uid !== user.uid) return fail(409, "already_linked", cors);
  if (record.plan === "trial" || !record.stripeCustomer || !record.stripeSubscription) return fail(403, "forbidden", cors);
  if (record.status !== "active") return fail(403, "disabled_key", cors);
  const held = await callAccess(env, record.stripeSubscription);
  if (held.blocked) return fail(403, "disabled_key", cors);
  const customerEmail = await retrieveCustomerEmail(env, record.stripeCustomer);
  if (customerEmail === null || customerEmail.toLowerCase() !== user.email.toLowerCase()) return fail(403, "forbidden", cors);
  if (account.checkout && account.keyHash !== hash) {
    const order = await standingOrder(env, account.checkout);
    if (order !== null && order !== record.stripeSubscription) return fail(409, "already_linked", cors);
  }
  const result = await callKeyOp(env.CLAIM, record.stripeSubscription, { type: "link", hash, uid: user.uid, hint: presented.slice(-4) });
  if (!result.ok) return fail(result.status, result.error, cors);
  const moved = await callAccountOp(env.CLAIM, user.uid, { op: "attach", hash });
  if (!moved.ok) return fail(moved.status, moved.error, cors);
  if (held.limit !== undefined || held.grant) {
    const own = await callAccess(env, user.uid);
    await callAccess(env, user.uid, { limit: own.limit ?? held.limit, grant: pickGrant(own, held.grant, deps.now()) });
    await callAccess(env, record.stripeSubscription, { limit: null, grant: null });
  }
  return json(200, await accountView(env, deps, user, ip, moved.account, result.record, twoStep), cors);
}

async function setIps(request: Request, env: Env, deps: Deps, user: VerifiedUser, ip: string | null, cors: Record<string, string>, twoStep: boolean): Promise<Response> {
  const body = await jsonBody(request, cors);
  if (body instanceof Response) return body;
  const account = await readAccount(env, user.uid);
  const current = await currentRecord(env, account);
  if (current === null) return fail(409, "no_key", cors);
  const ips = canonicalIps(body.ips);
  if (ips === null) return fail(400, "bad_request", cors);
  const result = await runKeyOp(env, user.uid, current, { type: "ips", uid: user.uid, ips });
  if (!result.ok) return fail(result.status, result.error, cors);
  return json(200, await accountView(env, deps, user, ip, account, result.record, twoStep), cors);
}

function isClosed(record: KeyRecord): boolean {
  return record.status === "revoked" && record.uid === undefined;
}

async function billing(env: Env, user: VerifiedUser, cors: Record<string, string>): Promise<Response> {
  const record = await currentRecord(env, await readAccount(env, user.uid));
  if (record === null || !record.stripeCustomer) return fail(409, "no_key", cors);
  const hash = await env.KEYS.get(`sub:${record.stripeSubscription}`);
  const mapped = hash === null ? null : await getRecord(env, hash);
  const owned = mapped === null || isClosed(mapped) ? record : mapped;
  if (owned.uid !== user.uid && !isClosed(owned)) return fail(409, "no_key", cors);
  try {
    return json(200, { url: await createPortalSession(env, record.stripeCustomer) }, cors);
  } catch {
    return fail(503, "data_unavailable", cors);
  }
}

export async function closeUser(env: Env, uid: string): Promise<Outcome<object>> {
  const { keyHash, pastSubscriptions = [] } = await readAccount(env, uid);
  const record = keyHash === null ? null : await getRecord(env, keyHash);
  if (keyHash !== null && record === null) return refuse(503, "data_unavailable");
  const allowed = await callAccountOp(env.CLAIM, uid, { op: "close", hash: keyHash, final: false });
  if (!allowed.ok) return allowed;
  const subscriptions = new Set([...pastSubscriptions, record?.stripeSubscription]);
  for (const check of [true, false]) {
    for (const subscription of subscriptions) {
      if (!subscription) continue;
      const closed = await callKeyOp(env.CLAIM, subscription, { type: "close", uid, check });
      if (!closed.ok && closed.error !== "no_key") return closed;
    }
  }
  const result = await callAccountOp(env.CLAIM, uid, { op: "close", hash: keyHash, final: true });
  if (!result.ok) return result;
  await callAccess(env, uid, { limit: null, grant: null });
  return { ok: true };
}

async function closeAccount(env: Env, deps: Deps, user: VerifiedUser, cors: Record<string, string>): Promise<Response> {
  if (seconds(deps.now()) - user.authTime > RECENT_SIGN_IN_S) return fail(403, "recent_sign_in_required", cors);
  const closed = await closeUser(env, user.uid);
  return closed.ok ? json(200, { deleted: true }, cors) : fail(closed.status, closed.error, cors);
}

async function twoStepRoute(request: Request, env: Env, deps: Deps, user: VerifiedUser, action: string, ip: string | null, cors: Record<string, string>): Promise<Response> {
  if (request.method !== "POST") return fail(404, "not_found", cors);
  const hit = await callLimiter(env.LIMITER, `2fa:${user.uid}:${ipBucket(ip ?? "unknown")}`, "hit", CHANGE_LIMIT, CHANGE_WINDOW_MS);
  if (!hit.ok) return fail(429, "too_many_requests", cors);
  const body = await jsonBody(request, cors);
  if (body instanceof Response) return body;
  const hasKey = async () => (await currentRecord(env, await readAccount(env, user.uid))) !== null;
  return handleTwoStep({ env, deps, user, ip, cors, action, body, hasKey });
}

export async function handleAccount(request: Request, env: Env, deps: Deps, path: string, origin: string | null, ip: string | null): Promise<Response> {
  if (origin === null) return env.ACCOUNTS === "on" ? fail(403, "forbidden_origin") : fail(404, "not_found");
  const cors = accountCors(origin);
  if (request.method === "OPTIONS") return new Response(null, { status: 204, headers: cors });
  if (env.ACCOUNTS !== "on") return fail(404, "not_found", cors);
  const user = await signedIn(request, env, deps, cors, request.method === "DELETE" && path === "account");
  if (user instanceof Response) return user;
  if (path.startsWith("account/2fa/")) return twoStepRoute(request, env, deps, user, path.slice("account/2fa/".length), ip, cors);
  const gate = await twoStepGate(request, env, deps, user.uid, cors);
  if (gate instanceof Response) return gate;
  if (request.method !== "GET") {
    const hit = await callLimiter(env.LIMITER, `account:${user.uid}`, "hit", CHANGE_LIMIT, CHANGE_WINDOW_MS);
    if (!hit.ok) return fail(429, "too_many_requests", cors);
  }
  switch (`${request.method} ${path}`) {
    case "GET account": {
      const account = await readAccount(env, user.uid);
      return json(200, await accountView(env, deps, user, ip, account, await currentRecord(env, account), gate.on), cors);
    }
    case "DELETE account":
      return closeAccount(env, deps, user, cors);
    case "POST account/trial":
      return createTrial(env, deps, user, cors);
    case "POST account/key":
      return rotateKey(env, deps, user, cors);
    case "POST account/link":
      return linkKey(request, env, deps, user, ip, cors, gate.on);
    case "PUT account/ips":
      return setIps(request, env, deps, user, ip, cors, gate.on);
    case "POST account/billing":
      return billing(env, user, cors);
    default:
      return fail(404, "not_found", cors);
  }
}
