import { firebase } from "./index.js";

const BATCH = 100;

export async function usersById(env, uids) {
  const found = {};
  for (let at = 0; at < uids.length; at += BATCH) {
    const { users = [] } = await firebase(env, "lookup", { localId: uids.slice(at, at + BATCH) });
    for (const user of users) found[user.localId] = { email: user.email ?? null, joined: Math.floor(Number(user.createdAt) / 1000) || null };
  }
  return found;
}

export async function confirmedUser(env, email) {
  const { users = [] } = await firebase(env, "lookup", { email: [email] });
  return users.find((user) => user.emailVerified)?.localId ?? null;
}
