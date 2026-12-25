import { callLock, callSync, callUnlock } from "./claim";
import { normaliseEmail, readAccount, writeAccount, type AccountRecord } from "./accounts";
import { callUsage } from "./daily";
import type { Deps, Env } from "./env";
import { KeyUnavailable, verifyIdToken, type VerifiedUser } from "./firebase";
import { fail, json, readCapped } from "./http";
import { canonicalIps } from "./ip";
import { bearer, getRecord, KEY_FORMAT, limitFor, meterOf, newKey, newMeter, nextUtcMidnight, putRecord, sha256Hex, TRIAL_LIMIT, utcDay, type KeyRecord, type KeyStatus } from "./keys";
import { createPortalSession, retrieveCustomerEmail } from "./stripe";

const MAX_ACCOUNT_BODY = 4096;
const PLAN_STATUS: Record<KeyStatus, string> = { active: "active", disabled: "past_due", revoked: "canceled" };

export function accountCors(origin: string): Record<string, string> {
  return {
    "access-control-allow-origin": origin,
    "access-control-allow-methods": "GET, POST, PUT, OPTIONS",
    "access-control-allow-headers": "authorization, content-type",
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

export async function signedIn(request: Request, env: Env, deps: Deps, cors: Record<string, string>): Promise<VerifiedUser | Response> {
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
  if (!user.emailVerified) return fail(403, "email_not_verified", cors);
  return user;
}

export async function hasPaidKey(env: Env, uid: string): Promise<boolean> {
  const account = await readAccount(env, uid);
  if (account.keyHash === null) return false;
  const record = await getRecord(env, account.keyHash);
  return record !== null && record.plan !== "trial" && record.status === "active";
}

function planView(record: KeyRecord) {
  const ending = record.cancelAtPeriodEnd === true || record.status === "revoked";
  return {
    tier: record.plan,
    status: PLAN_STATUS[record.status],
    renewsAt: ending ? null : iso(record.periodEnd),
    endsAt: ending ? iso(record.periodEnd) : null,
  };
}

async function accountView(env: Env, deps: Deps, user: VerifiedUser, ip: string | null) {
  const account = await readAccount(env, user.uid);
  const record = account.keyHash === null ? null : await getRecord(env, account.keyHash);
  const day = utcDay(deps.now());
  const usage = account.keyHash !== null && record !== null ? await callUsage(env.DAILY, meterOf(account.keyHash, record), day) : null;
  const trial = account.trialMeter === null ? null : await callUsage(env.DAILY, account.trialMeter, day);
  const lifetime = record?.plan === "trial";
  return {
    email: user.email,
    plan: record === null ? null : planView(record),
    key: record === null ? null : { hint: record.hint ?? null, created: iso(record.created) },
    usage:
      usage === null || record === null
        ? null
        : {
            today: usage.today,
            limit: limitFor(env, record.plan),
            resetsAt: lifetime ? null : iso(nextUtcMidnight(deps.now())),
            total: usage.total,
            since: usage.since,
            days: usage.days,
          },
    trial: {
      limit: TRIAL_LIMIT,
      used: Math.min(trial?.total ?? 0, TRIAL_LIMIT),
      available: account.trialMeter === null && account.keyHash === null,
    },
    ips: record?.ips ?? [],
    yourIp: ip,
    canManageBilling: Boolean(record?.stripeCustomer),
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
  const account = await readAccount(env, user.uid);
  if (account.keyHash !== null) return fail(409, "already_linked", cors);
  if (account.trialMeter !== null) return fail(409, "trial_used", cors);
  const userLock = `trial:${user.uid}`;
  if (!(await callLock(env.CLAIM, userLock))) return fail(409, "trial_used", cors);
  if (!(await callLock(env.CLAIM, `trial-mail:${normaliseEmail(user.email)}`))) {
    await callUnlock(env.CLAIM, userLock);
    return fail(409, "trial_used", cors);
  }
  const key = newKey();
  const hash = await sha256Hex(key);
  const meter = newMeter();
  await putRecord(env, hash, {
    plan: "trial",
    status: "active",
    stripeCustomer: "",
    stripeSubscription: "",
    created: seconds(deps.now()),
    meter,
    hint: key.slice(-4),
    ips: [],
    uid: user.uid,
  });
  await writeAccount(env, user.uid, { keyHash: hash, trialMeter: meter });
  return json(201, { key }, cors);
}

async function rotateKey(env: Env, deps: Deps, user: VerifiedUser, cors: Record<string, string>): Promise<Response> {
  const account = await readAccount(env, user.uid);
  const old = account.keyHash === null ? null : await getRecord(env, account.keyHash);
  if (account.keyHash === null || old === null || old.status === "revoked") return fail(409, "no_key", cors);
  const key = newKey();
  const hash = await sha256Hex(key);
  await putRecord(env, hash, { ...old, meter: meterOf(account.keyHash, old), hint: key.slice(-4), created: seconds(deps.now()) });
  if (old.stripeSubscription) await env.KEYS.put(`sub:${old.stripeSubscription}`, hash);
  await writeAccount(env, user.uid, { ...account, keyHash: hash });
  await putRecord(env, account.keyHash, { ...old, status: "revoked" });
  return json(200, { key }, cors);
}

async function linkKey(request: Request, env: Env, deps: Deps, user: VerifiedUser, ip: string | null, cors: Record<string, string>): Promise<Response> {
  const body = await jsonBody(request, cors);
  if (body instanceof Response) return body;
  const account = await readAccount(env, user.uid);
  if (account.keyHash !== null) return fail(409, "already_linked", cors);
  const presented = body.key;
  if (typeof presented !== "string" || !KEY_FORMAT.test(presented)) return fail(400, "invalid_key", cors);
  const hash = await sha256Hex(presented);
  const record = await getRecord(env, hash);
  if (record === null) return fail(400, "invalid_key", cors);
  if (record.uid !== undefined) return fail(409, "already_linked", cors);
  if (record.plan === "trial" || !record.stripeCustomer) return fail(403, "forbidden", cors);
  if (record.status !== "active") return fail(403, "disabled_key", cors);
  const customerEmail = await retrieveCustomerEmail(env, record.stripeCustomer);
  if (customerEmail === null || customerEmail.toLowerCase() !== user.email.toLowerCase()) return fail(403, "forbidden", cors);
  await putRecord(env, hash, { ...record, uid: user.uid });
  await writeAccount(env, user.uid, { ...account, keyHash: hash });
  if (record.stripeSubscription) await callSync(env.CLAIM, record.stripeSubscription).catch(() => null);
  return json(200, await accountView(env, deps, user, ip), cors);
}

async function setIps(request: Request, env: Env, deps: Deps, user: VerifiedUser, ip: string | null, cors: Record<string, string>): Promise<Response> {
  const body = await jsonBody(request, cors);
  if (body instanceof Response) return body;
  const account = await readAccount(env, user.uid);
  const record = account.keyHash === null ? null : await getRecord(env, account.keyHash);
  if (account.keyHash === null || record === null) return fail(409, "no_key", cors);
  const ips = canonicalIps(body.ips);
  if (ips === null) return fail(400, "bad_request", cors);
  await putRecord(env, account.keyHash, { ...record, ips });
  return json(200, await accountView(env, deps, user, ip), cors);
}

async function billing(env: Env, user: VerifiedUser, cors: Record<string, string>): Promise<Response> {
  const account: AccountRecord = await readAccount(env, user.uid);
  const record = account.keyHash === null ? null : await getRecord(env, account.keyHash);
  if (record === null || !record.stripeCustomer) return fail(409, "no_key", cors);
  try {
    return json(200, { url: await createPortalSession(env, record.stripeCustomer) }, cors);
  } catch {
    return fail(503, "data_unavailable", cors);
  }
}

export async function handleAccount(request: Request, env: Env, deps: Deps, path: string, origin: string | null, ip: string | null): Promise<Response> {
  if (origin === null) return fail(403, "forbidden_origin");
  const cors = accountCors(origin);
  if (request.method === "OPTIONS") return new Response(null, { status: 204, headers: cors });
  if (env.ACCOUNTS !== "on") return fail(404, "not_found", cors);
  const user = await signedIn(request, env, deps, cors);
  if (user instanceof Response) return user;
  switch (`${request.method} ${path}`) {
    case "GET account":
      return json(200, await accountView(env, deps, user, ip), cors);
    case "POST account/trial":
      return createTrial(env, deps, user, cors);
    case "POST account/key":
      return rotateKey(env, deps, user, cors);
    case "POST account/link":
      return linkKey(request, env, deps, user, ip, cors);
    case "PUT account/ips":
      return setIps(request, env, deps, user, ip, cors);
    case "POST account/billing":
      return billing(env, user, cors);
    default:
      return fail(404, "not_found", cors);
  }
}

