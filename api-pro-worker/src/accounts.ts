import { callLock, callUnlock } from "./claim";
import { clearUsage } from "./daily";
import type { Env } from "./env";
import { applyKeyOp, closedRecord, finishChange, getRecord, meterOf, putRecord, refuse, type KeyOp, type KeyRecord, type KeyResult, type Outcome } from "./keys";
import { standingOrder } from "./stripe";

export interface AccountRecord {
  keyHash: string | null;
  trialMeter: string | null;
  pastMeters?: string[];
  pastSubscriptions?: string[];
  checkout?: string;
}

export type AccountCall =
  | { op: "get" }
  | { op: "trial"; email: string; hash: string; meter: string; record: KeyRecord; free?: boolean }
  | { op: "attach"; hash: string; checkout?: string }
  | { op: "follow"; retired: string[]; hash: string }
  | { op: "checkout"; session: string }
  | { op: "close"; hash: string | null; final: boolean };

const EMPTY: AccountRecord = { keyHash: null, trialMeter: null };

export async function accountOperation(env: Env, storage: DurableObjectStorage, call: AccountCall): Promise<Outcome<{ account: AccountRecord }>> {
  const account = (await storage.get<AccountRecord>("account")) ?? EMPTY;
  if (call.op === "get") return { ok: true, account };
  if (call.op === "trial") return createTrial(env, storage, account, call);
  if (call.op === "attach") {
    if (call.checkout && account.checkout !== call.checkout) return refuse(409, "no_key");
    return attach(env, storage, account, call.hash);
  }
  if (call.op === "follow") return follow(storage, account, call);
  if (call.op === "close") return close(env, storage, account, call);
  return startCheckout(env, storage, account, call.session);
}

async function save(storage: DurableObjectStorage, account: AccountRecord): Promise<Outcome<{ account: AccountRecord }>> {
  await storage.put("account", account);
  return { ok: true, account };
}

async function follow(
  storage: DurableObjectStorage,
  account: AccountRecord,
  call: Extract<AccountCall, { op: "follow" }>,
): Promise<Outcome<{ account: AccountRecord }>> {
  if (account.keyHash === null || !call.retired.includes(account.keyHash)) return { ok: true, account };
  return save(storage, { ...account, keyHash: call.hash });
}

async function startCheckout(env: Env, storage: DurableObjectStorage, account: AccountRecord, session: string): Promise<Outcome<{ account: AccountRecord }>> {
  if (account.checkout && (await standingOrder(env, account.checkout)) !== null) return refuse(409, "already_linked");
  return save(storage, { ...account, checkout: session });
}

async function close(
  env: Env,
  storage: DurableObjectStorage,
  account: AccountRecord,
  { hash, final }: Extract<AccountCall, { op: "close" }>,
): Promise<Outcome<{ account: AccountRecord }>> {
  if (account.keyHash !== hash) return refuse(503, "data_unavailable");
  const record = hash === null ? null : await getRecord(env, hash);
  if (hash !== null && record === null) return refuse(503, "data_unavailable");
  const order = account.checkout ? await standingOrder(env, account.checkout, true) : null;
  if (order !== null) return refuse(409, order === record?.stripeSubscription ? "subscription_active" : "order_open");
  if (!final) return { ok: true, account };
  if (hash !== null && record !== null && !record.stripeSubscription) await putRecord(env, hash, closedRecord(record));
  const meters = [account.trialMeter, ...(account.pastMeters ?? []), hash !== null && record !== null ? meterOf(hash, record) : null];
  for (const meter of new Set(meters)) if (meter !== null) await clearUsage(env.DAILY, meter);
  await storage.delete("account");
  await storage.delete("twoStep");
  await storage.delete("twoStepNew");
  return { ok: true, account: EMPTY };
}

async function createTrial(
  env: Env,
  storage: DurableObjectStorage,
  account: AccountRecord,
  call: Extract<AccountCall, { op: "trial" }>,
): Promise<Outcome<{ account: AccountRecord }>> {
  if (call.free) return createFree(env, storage, account, call);
  if (account.keyHash !== null) return refuse(409, "already_linked");
  if (account.trialMeter !== null) return refuse(409, "trial_used");
  const mailLock = `trial-mail:${call.email}`;
  if (!(await callLock(env.CLAIM, mailLock))) return refuse(409, "trial_used");
  try {
    await putRecord(env, call.hash, call.record);
    return await save(storage, { ...account, keyHash: call.hash, trialMeter: call.meter });
  } catch (error) {
    await callUnlock(env.CLAIM, mailLock);
    throw error;
  }
}

async function createFree(
  env: Env,
  storage: DurableObjectStorage,
  account: AccountRecord,
  call: Extract<AccountCall, { op: "trial" }>,
): Promise<Outcome<{ account: AccountRecord }>> {
  const previous = account.keyHash === null ? null : await getRecord(env, account.keyHash);
  if (account.keyHash !== null && previous?.status !== "revoked") return refuse(409, "already_linked");
  const pastMeters = [...(account.pastMeters ?? [])];
  if (account.trialMeter !== null) pastMeters.push(account.trialMeter);
  if (account.keyHash !== null && previous !== null) pastMeters.push(meterOf(account.keyHash, previous));
  const pastSubscriptions = previous?.stripeSubscription ? [...new Set([...(account.pastSubscriptions ?? []), previous.stripeSubscription])] : account.pastSubscriptions;
  await callLock(env.CLAIM, `trial-mail:${call.email}`);
  await putRecord(env, call.hash, call.record);
  return save(storage, { ...account, keyHash: call.hash, trialMeter: call.meter, pastMeters, pastSubscriptions });
}

async function attach(env: Env, storage: DurableObjectStorage, account: AccountRecord, hash: string): Promise<Outcome<{ account: AccountRecord }>> {
  const incoming = await getRecord(env, hash);
  if (incoming?.status === "revoked") return { ok: true, account };
  const pastMeters = [...(account.pastMeters ?? [])];
  const pastSubscriptions = new Set(account.pastSubscriptions);
  if (account.keyHash !== null && account.keyHash !== hash) {
    const previous = await getRecord(env, account.keyHash);
    pastMeters.push(previous === null ? account.keyHash : meterOf(account.keyHash, previous));
    if (previous?.uid && previous.stripeSubscription && previous.stripeSubscription !== incoming?.stripeSubscription) {
      pastSubscriptions.add(previous.stripeSubscription);
    }
    if (previous !== null && previous.status !== "revoked") {
      if (previous.plan === "trial") {
        await putRecord(env, account.keyHash, closedRecord(previous));
      } else {
        console.log(`paid_key_replaced subscription=${previous.stripeSubscription}`);
      }
    }
  }
  return save(storage, { ...account, keyHash: hash, pastMeters, pastSubscriptions: [...pastSubscriptions] });
}

export async function trialKeyOperation(env: Env, storage: DurableObjectStorage, op: KeyOp): Promise<KeyResult> {
  const account = (await storage.get<AccountRecord>("account")) ?? EMPTY;
  if (account.keyHash === null) return refuse(409, "no_key");
  const base = await getRecord(env, account.keyHash);
  if (base !== null && base.plan !== "trial") return refuse(503, "data_unavailable");
  const result = applyKeyOp(op, account.keyHash, base);
  if (!result.ok) return result;
  await putRecord(env, result.hash, result.record);
  if (base === null || result.hash === account.keyHash) return result;
  const retired = account.keyHash;
  await storage.put("account", { ...account, keyHash: result.hash });
  await finishChange("trial", () => putRecord(env, retired, closedRecord(base)));
  return result;
}

export function normaliseEmail(email: string): string {
  const [local, domain] = email.trim().toLowerCase().split("@");
  const mailbox = local.split("+")[0];
  if (domain === "gmail.com" || domain === "googlemail.com") return `${mailbox.replace(/\./g, "")}@gmail.com`;
  return `${mailbox}@${domain}`;
}
