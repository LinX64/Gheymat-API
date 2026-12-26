const ATTEMPTS = 5;
const LOCK_MS = 15 * 60_000;
const LONGEST_LOCK_MS = 86_400_000;
export const UNLOCK_MS = 10 * 60_000;
export const SIGNED_MS = 8 * 3_600_000;
const KEEP_MS = 364 * 86_400_000;
const SHOWN = 200;
const PRUNE = 100;
const DAY_MS = 86_400_000;
const GONE_MS = 30 * DAY_MS;

const name = (at) => `log:${String(at).padStart(15, "0")}`;

export class Ledger {
  constructor(state) {
    this.storage = state.storage;
  }

  async fetch(request) {
    const { op, ...input } = await request.json();
    const operations = { unlock: this.unlock, unlocked: this.unlocked, signed: this.signed, signout: this.signout, names: this.names, rename: this.rename, start: this.start, finish: this.finish, history: this.history };
    return Response.json(await operations[op].call(this, input));
  }

  async unlock({ step, who, token, now, print, signin }) {
    const pinned = await this.storage.get("owner");
    if (signin && pinned?.print === print && pinned.who !== who) return { ok: false, error: "wrong_account" };
    const before = await this.storage.get("tries");
    const stored = before?.print === print ? before : null;
    const tries = stored && (now < stored.until || stored.count < ATTEMPTS) ? stored : { count: 0, until: now + LOCK_MS, locks: stored?.locks ?? 0, print };
    if (tries.count >= ATTEMPTS) return { ok: false, error: "locked", until: tries.until };
    const last = (await this.storage.get("step")) ?? 0;
    if (step === null || step <= last) {
      const count = tries.count + 1;
      if (count < ATTEMPTS) await this.storage.put("tries", { ...tries, count });
      else {
        await this.storage.put("tries", { count, until: now + Math.min(LOCK_MS * 2 ** tries.locks, LONGEST_LOCK_MS), locks: tries.locks + 1, print });
        const { key } = await this.start({ entry: { id: "", email: null, action: { type: "locked" }, why: "" }, now });
        await this.finish({ key });
      }
      return { ok: false, error: "wrong_code" };
    }
    const until = now + UNLOCK_MS;
    await this.storage.put({ step, session: { token, who, until } });
    await this.storage.delete("tries");
    if (signin) await this.open({ token: signin, print, who, now });
    return { ok: true, until };
  }

  async open({ token, print, who, now }) {
    for (const [key, old] of await this.storage.list({ prefix: "signin:" })) if (now >= old.until) await this.storage.delete(key);
    await this.storage.put({ [`signin:${token}`]: { who, print, until: now + SIGNED_MS }, owner: { who, print } });
  }

  async signed({ token, print, now }) {
    const found = await this.storage.get(`signin:${token}`);
    return { who: found && found.print === print && now < found.until ? found.who : null };
  }

  async signout() {
    await this.storage.delete([...(await this.storage.list({ prefix: "signin:" })).keys(), "session"]);
    return { ok: true };
  }

  async unlocked({ who, token, now }) {
    const session = await this.storage.get("session");
    const ok = Boolean(session && token && session.token === token && session.who === who && now < session.until);
    return { until: ok ? session.until : null };
  }

  async names({ keys, complete, now }) {
    const known = new Set(keys);
    const found = {};
    for (const [key, one] of await this.storage.list({ prefix: "name:" })) {
      const who = key.slice(5);
      if (known.has(who)) {
        found[who] = one.name;
        if (now - one.seen > DAY_MS) await this.storage.put(key, { ...one, seen: now });
      } else if (complete && now - one.seen > GONE_MS) await this.storage.delete(key);
    }
    return { names: found };
  }

  async rename({ who, name, now }) {
    if (name) await this.storage.put(`name:${who}`, { name, seen: now });
    else await this.storage.delete(`name:${who}`);
    return { ok: true };
  }

  async start({ entry, now }) {
    const key = `${name(now)}-${crypto.randomUUID()}`;
    await this.storage.put(key, { ...entry, at: now, state: "started" });
    if ((await this.storage.getAlarm()) === null) await this.storage.setAlarm(now + DAY_MS);
    return { key };
  }

  async alarm() {
    const now = Date.now();
    for (;;) {
      const old = await this.storage.list({ prefix: "log:", end: name(now - KEEP_MS), limit: PRUNE });
      if (old.size === 0) break;
      await this.storage.delete([...old.keys()]);
    }
    if ((await this.storage.list({ prefix: "log:", limit: 1 })).size > 0) await this.storage.setAlarm(now + DAY_MS);
  }

  async finish({ key, error, forget }) {
    const entry = await this.storage.get(key);
    await this.storage.put(key, { ...entry, state: error ? "failed" : "done", ...(error ? { error } : {}) });
    if (forget && !error) {
      await this.storage.delete([`name:${forget.id.toLowerCase()}`, `name:${forget.email.toLowerCase()}`]);
      for (const [other, old] of await this.storage.list({ prefix: "log:" })) {
        if (old.id === forget.id || old.email?.toLowerCase() === forget.email.toLowerCase()) await this.storage.put(other, { ...old, email: null, why: "" });
      }
    }
    return { ok: true };
  }

  async history() {
    return { entries: [...(await this.storage.list({ prefix: "log:", reverse: true, limit: SHOWN })).values()] };
  }
}
