import type { Env } from "./env";
import { getRecord, putRecord } from "./keys";

export interface AccountRecord {
  keyHash: string | null;
  trialMeter: string | null;
}

export async function readAccount(env: Env, uid: string): Promise<AccountRecord> {
  const stored = await env.KEYS.get<AccountRecord>(`acct:${uid}`, { type: "json" });
  return stored ?? { keyHash: null, trialMeter: null };
}

export async function writeAccount(env: Env, uid: string, account: AccountRecord): Promise<void> {
  await env.KEYS.put(`acct:${uid}`, JSON.stringify(account));
}

export async function attachPurchase(env: Env, uid: string, hash: string): Promise<void> {
  const account = await readAccount(env, uid);
  if (account.keyHash !== null && account.keyHash !== hash) {
    const previous = await getRecord(env, account.keyHash);
    if (previous?.plan === "trial" && previous.status !== "revoked") {
      await putRecord(env, account.keyHash, { ...previous, status: "revoked" });
    }
  }
  await writeAccount(env, uid, { ...account, keyHash: hash });
}

export function normaliseEmail(email: string): string {
  const [local, domain] = email.trim().toLowerCase().split("@");
  if (domain !== "gmail.com" && domain !== "googlemail.com") return `${local}@${domain}`;
  return `${local.split("+")[0].replace(/\./g, "")}@gmail.com`;
}
