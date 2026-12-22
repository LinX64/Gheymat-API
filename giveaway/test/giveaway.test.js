import { test, mock } from "node:test";
import assert from "node:assert/strict";
import worker, { TEXTS, addPrizes, authorize, dispatch, generateCode, makeTelegram, safeEqual } from "../index.js";

class FakeStorage {
  constructor() {
    this.map = new Map();
  }

  async get(key) {
    if (Array.isArray(key) && key.length > 128) throw new Error("too many keys");
    if (Array.isArray(key)) return new Map(key.filter((name) => this.map.has(name)).map((name) => [name, this.map.get(name)]));
    return this.map.has(key) ? structuredClone(this.map.get(key)) : undefined;
  }

  async put(key, value) {
    const entries = typeof key === "object" ? Object.entries(key) : [[key, value]];
    for (const [name, stored] of entries) this.map.set(name, structuredClone(stored));
  }

  async delete(key) {
    return this.map.delete(key);
  }

  async list({ prefix = "" } = {}) {
    const found = new Map();
    for (const [key, value] of this.map) if (key.startsWith(prefix)) found.set(key, structuredClone(value));
    return found;
  }
}

const CODES = ["AAAAAAAAAA", "BBBBBBBBBB", "CCCCCCCCCC", "DDDDDDDDDD"];

function setup() {
  const storage = new FakeStorage();
  const calls = [];
  const members = new Map();
  const queue = [...CODES];
  const env = {
    MINT_SECRET: "fake-mint-secret",
    ADMIN_SECRET: "fake-admin-secret",
    TELEGRAM_WEBHOOK_SECRET: "fake-hook-secret",
    BOT_USERNAME: "fake_bot",
    CHANNEL: "@fake_channel",
    CHANNEL_URL: "https://t.me/fake_channel",
    APP_STORE_ID: "123456789",
  };
  const telegram = async (method, payload) => {
    calls.push({ method, payload });
    if (method === "getChatMember") {
      const member = members.get(payload.user_id);
      return { ok: Boolean(member), result: member };
    }
    return { ok: true, result: {} };
  };
  const deps = { storage, env, telegram, makeCode: () => queue.shift() };
  return { deps, storage, calls, members, env };
}

async function call(deps, method, path, { headers = {}, body } = {}) {
  const request = new Request(`https://giveaway.test${path}`, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const status = authorize(request, deps.env);
  if (status !== 200) return new Response(null, { status });
  return dispatch(deps, request);
}

const bearer = (secret) => ({ Authorization: `Bearer ${secret}` });
const mint = (deps, igId) =>
  call(deps, "POST", "/mint", { headers: bearer(deps.env.MINT_SECRET), body: { ig_id: igId } });
const loadPool = (deps, body) =>
  call(deps, "POST", "/pool", { headers: bearer(deps.env.ADMIN_SECRET), body });
const hook = (deps, update) =>
  call(deps, "POST", "/telegram", {
    headers: { "X-Telegram-Bot-Api-Secret-Token": deps.env.TELEGRAM_WEBHOOK_SECRET },
    body: update,
  });

const message = (userId, text, type = "private") => ({
  update_id: 1,
  message: { chat: { id: userId, type }, from: { id: userId }, text },
});
const press = (userId, data, type = "private") => ({
  update_id: 2,
  callback_query: { id: "query-1", from: { id: userId }, data, message: { chat: { id: userId, type } } },
});

const sent = (calls) => calls.filter((c) => c.method === "sendMessage").map((c) => c.payload);
const lastSent = (calls) => sent(calls).at(-1);
const buttons = (payload) => payload.reply_markup.inline_keyboard.flat();
const memberUser = (members, id, member = { status: "member" }) => members.set(id, member);

async function mintFor(deps, igId) {
  const res = await mint(deps, igId);
  return (await res.json()).code;
}

async function readyToClaim(userId = 7) {
  const world = setup();
  await loadPool(world.deps, { ios: ["FAKE-IOS-1", "FAKE-IOS-2"], android: ["FAKE-AND-1"] });
  const code = await mintFor(world.deps, "ig-1");
  memberUser(world.members, userId);
  return { ...world, code };
}

test("generateCode uses ten unambiguous characters", () => {
  for (let i = 0; i < 300; i++) {
    const code = generateCode();
    assert.equal(code.length, 10);
    assert.match(code, /^[^0O1Il]{10}$/);
    assert.match(code, /^[A-Za-z0-9]{10}$/);
  }
});

test("safeEqual compares exactly", () => {
  assert.equal(safeEqual("abc", "abc"), true);
  assert.equal(safeEqual("abc", "abd"), false);
  assert.equal(safeEqual("abc", "abcd"), false);
  assert.equal(safeEqual("", "abc"), false);
});

test("mint rejects missing or wrong bearer", async () => {
  const { deps } = setup();
  const none = await call(deps, "POST", "/mint", { body: { ig_id: "x" } });
  const wrong = await call(deps, "POST", "/mint", { headers: bearer("nope"), body: { ig_id: "x" } });
  const adminSecret = await call(deps, "POST", "/mint", { headers: bearer(deps.env.ADMIN_SECRET), body: { ig_id: "x" } });
  assert.deepEqual([none.status, wrong.status, adminSecret.status], [401, 401, 401]);
});

test("empty configured secret never authenticates", async () => {
  const { deps } = setup();
  deps.env.MINT_SECRET = "";
  const res = await call(deps, "POST", "/mint", { headers: { Authorization: "Bearer " }, body: { ig_id: "x" } });
  assert.equal(res.status, 401);
});

test("mint rejects missing or empty ig_id", async () => {
  const { deps } = setup();
  assert.equal((await mint(deps, undefined)).status, 400);
  assert.equal((await mint(deps, "")).status, 400);
  assert.equal((await mint(deps, "   ")).status, 400);
  const garbage = await call(deps, "POST", "/mint", { headers: bearer(deps.env.MINT_SECRET) });
  assert.equal(garbage.status, 400);
});

test("mint returns code and link, idempotent per ig_id", async () => {
  const { deps } = setup();
  const first = await (await mint(deps, "ig-1")).json();
  const again = await (await mint(deps, "ig-1")).json();
  const other = await (await mint(deps, "ig-2")).json();
  assert.equal(first.code, "AAAAAAAAAA");
  assert.equal(first.link, "https://t.me/fake_bot?start=AAAAAAAAAA");
  assert.deepEqual(again, first);
  assert.notEqual(other.code, first.code);
});

test("mint skips a colliding code", async () => {
  const { deps } = setup();
  const queue = ["AAAAAAAAAA", "AAAAAAAAAA", "BBBBBBBBBB"];
  deps.makeCode = () => queue.shift();
  await mint(deps, "ig-1");
  const second = await (await mint(deps, "ig-2")).json();
  assert.equal(second.code, "BBBBBBBBBB");
});

test("pool needs admin bearer", async () => {
  const { deps } = setup();
  const noAuth = await call(deps, "GET", "/pool");
  const mintSecret = await call(deps, "GET", "/pool", { headers: bearer(deps.env.MINT_SECRET) });
  const post = await call(deps, "POST", "/pool", { body: { ios: ["X"] } });
  assert.deepEqual([noAuth.status, mintSecret.status, post.status], [401, 401, 401]);
});

test("pool appends, dedupes and counts", async () => {
  const { deps } = setup();
  const first = await loadPool(deps, { ios: ["I-1", "I-2", "I-2"], android: ["A-1"] });
  assert.deepEqual(await first.json(), { ios: 2, android: 1 });
  const second = await loadPool(deps, { ios: ["I-2", "I-3"] });
  assert.deepEqual(await second.json(), { ios: 3, android: 1 });
  const status = await call(deps, "GET", "/pool", { headers: bearer(deps.env.ADMIN_SECRET) });
  assert.deepEqual(await status.json(), { ios: 3, android: 1, given: 0 });
});

test("pool loads more codes than one storage read allows", async () => {
  const storage = new FakeStorage();
  const codes = Array.from({ length: 300 }, (_, index) => `CODE${index}`);
  const counts = await addPrizes(storage, { ios: codes, android: [] });
  assert.equal(counts.ios, 300);
});

test("pool rejects malformed bodies", async () => {
  const { deps } = setup();
  assert.equal((await loadPool(deps, { ios: "I-1" })).status, 400);
  assert.equal((await loadPool(deps, { android: [1] })).status, 400);
  assert.equal((await loadPool(deps, undefined)).status, 400);
});

test("unknown route is 404", async () => {
  const { deps } = setup();
  assert.equal((await call(deps, "GET", "/nothing")).status, 404);
  assert.equal((await call(deps, "GET", "/mint")).status, 404);
});

test("telegram webhook checks the secret header", async () => {
  const { deps, calls } = setup();
  const missing = await call(deps, "POST", "/telegram", { body: message(7, "/start") });
  const wrong = await call(deps, "POST", "/telegram", {
    headers: { "X-Telegram-Bot-Api-Secret-Token": "nope" },
    body: message(7, "/start"),
  });
  assert.deepEqual([missing.status, wrong.status], [401, 401]);
  assert.equal(calls.length, 0);
  assert.equal((await hook(deps, message(7, "/start"))).status, 200);
});

test("webhook answers 200 for junk bodies", async () => {
  const { deps } = setup();
  const res = await call(deps, "POST", "/telegram", {
    headers: { "X-Telegram-Bot-Api-Secret-Token": deps.env.TELEGRAM_WEBHOOK_SECRET },
  });
  assert.equal(res.status, 200);
  assert.equal((await hook(deps, { update_id: 3 })).status, 200);
});

test("unknown code via start link and bare code", async () => {
  const { deps, calls } = setup();
  await hook(deps, message(7, "/start ZZZZZZZZZZ"));
  assert.equal(lastSent(calls).text, TEXTS.unknownCode);
  await hook(deps, message(7, "YYYYYYYYYY"));
  assert.equal(lastSent(calls).text, TEXTS.unknownCode);
  assert.equal(calls.filter((c) => c.method === "getChatMember").length, 0);
});

test("start without code and other text ask for a code", async () => {
  const { deps, calls } = setup();
  await hook(deps, message(7, "/start"));
  assert.equal(lastSent(calls).text, TEXTS.needCode);
  await hook(deps, message(7, "hello there"));
  assert.equal(lastSent(calls).text, TEXTS.needCode);
  await hook(deps, { update_id: 4, message: { chat: { id: 7, type: "private" }, from: { id: 7 } } });
  assert.equal(sent(calls).length, 2);
});

test("non member gets the join keyboard", async () => {
  const { deps, calls, members, code } = await readyToClaim();
  members.delete(7);
  await hook(deps, message(7, `/start ${code}`));
  const reply = lastSent(calls);
  assert.equal(reply.text, TEXTS.joinFirst);
  assert.equal(reply.chat_id, 7);
  assert.deepEqual(buttons(reply), [
    { text: TEXTS.joinButton, url: "https://t.me/fake_channel" },
    { text: TEXTS.checkButton, callback_data: `check:${code}` },
  ]);
  const lookup = calls.find((c) => c.method === "getChatMember");
  assert.deepEqual(lookup.payload, { chat_id: "@fake_channel", user_id: 7 });
});

test("member gets the platform buttons", async () => {
  const { deps, calls, code } = await readyToClaim();
  await hook(deps, message(7, `/start ${code}`));
  const reply = lastSent(calls);
  assert.equal(reply.text, TEXTS.choosePlatform);
  assert.deepEqual(
    buttons(reply).map((b) => b.callback_data),
    [`prize:ios:${code}`, `prize:android:${code}`],
  );
});

test("bare code works like a start link", async () => {
  const { deps, calls, code } = await readyToClaim();
  await hook(deps, message(7, code));
  assert.equal(lastSent(calls).text, TEXTS.choosePlatform);
});

test("membership statuses", async () => {
  const cases = [
    [{ status: "creator" }, true],
    [{ status: "administrator" }, true],
    [{ status: "member" }, true],
    [{ status: "restricted", is_member: true }, true],
    [{ status: "restricted", is_member: false }, false],
    [{ status: "left" }, false],
    [{ status: "kicked" }, false],
  ];
  for (const [member, allowed] of cases) {
    const { deps, calls, members, code } = await readyToClaim();
    members.set(7, member);
    await hook(deps, message(7, `/start ${code}`));
    const expected = allowed ? TEXTS.choosePlatform : TEXTS.joinFirst;
    assert.equal(lastSent(calls).text, expected, JSON.stringify(member));
  }
});

test("failed getChatMember counts as not a member", async () => {
  const { deps, calls, code } = await readyToClaim();
  deps.telegram = async (method, payload) => {
    if (method === "getChatMember") throw new Error("network");
    calls.push({ method, payload });
    return { ok: true };
  };
  await hook(deps, message(7, `/start ${code}`));
  assert.equal(lastSent(calls).text, TEXTS.joinFirst);
});

test("check button re-checks membership and answers the callback", async () => {
  const { deps, calls, members, code } = await readyToClaim();
  members.delete(7);
  await hook(deps, press(7, `check:${code}`));
  assert.equal(lastSent(calls).text, TEXTS.joinFirst);
  memberUser(members, 7);
  await hook(deps, press(7, `check:${code}`));
  assert.equal(lastSent(calls).text, TEXTS.choosePlatform);
  const answers = calls.filter((c) => c.method === "answerCallbackQuery");
  assert.equal(answers.length, 2);
  assert.equal(answers[0].payload.callback_query_id, "query-1");
});

test("prize pops from the chosen pool and is recorded", async () => {
  const { deps, calls, storage, code } = await readyToClaim();
  await hook(deps, press(7, `prize:ios:${code}`));
  const reply = lastSent(calls);
  assert.equal(reply.parse_mode, "HTML");
  assert.ok(reply.text.includes("<code>FAKE-IOS-1</code>"));
  assert.ok(reply.text.includes("https://apps.apple.com/redeem?ctx=offercodes&amp;id=123456789&amp;code=FAKE-IOS-1"));
  assert.deepEqual(await storage.get("pool:ios"), ["FAKE-IOS-2"]);
  assert.deepEqual(await storage.get("pool:android"), ["FAKE-AND-1"]);
  assert.equal((await storage.get("tg:7")), code);
  const record = await storage.get(`code:${code}`);
  assert.equal(record.telegramId, 7);
  assert.equal(record.prize, "FAKE-IOS-1");
  assert.ok(calls.some((c) => c.method === "answerCallbackQuery"));
  const status = await call(deps, "GET", "/pool", { headers: bearer(deps.env.ADMIN_SECRET) });
  assert.deepEqual(await status.json(), { ios: 1, android: 1, given: 1 });
});

test("android prize uses the Play redeem link", async () => {
  const { deps, calls, storage, code } = await readyToClaim();
  await hook(deps, press(7, `prize:android:${code}`));
  const reply = lastSent(calls);
  assert.ok(reply.text.includes("<code>FAKE-AND-1</code>"));
  assert.ok(reply.text.includes("https://play.google.com/redeem?code=FAKE-AND-1"));
  assert.deepEqual(await storage.get("pool:android"), []);
});

test("a second telegram user cannot use the same code", async () => {
  const { deps, calls, storage, members, code } = await readyToClaim();
  await hook(deps, press(7, `prize:ios:${code}`));
  memberUser(members, 8);
  await hook(deps, message(8, `/start ${code}`));
  assert.equal(lastSent(calls).text, TEXTS.codeUsed);
  await hook(deps, press(8, `prize:ios:${code}`));
  assert.equal(lastSent(calls).text, TEXTS.codeUsed);
  assert.equal(await storage.get("tg:8"), undefined);
  assert.deepEqual(await storage.get("pool:ios"), ["FAKE-IOS-2"]);
});

test("the same user asking again gets the same prize and the pool holds", async () => {
  const { deps, calls, storage, code } = await readyToClaim();
  await hook(deps, press(7, `prize:ios:${code}`));
  await hook(deps, message(7, `/start ${code}`));
  const resent = lastSent(calls);
  assert.equal(resent.parse_mode, "HTML");
  assert.ok(resent.text.includes("<code>FAKE-IOS-1</code>"));
  assert.ok(resent.text.startsWith(TEXTS.alreadyClaimed("FAKE-IOS-1", "").split("\n")[0]));
  await hook(deps, press(7, `prize:android:${code}`));
  assert.ok(lastSent(calls).text.includes("<code>FAKE-IOS-1</code>"));
  assert.deepEqual(await storage.get("pool:ios"), ["FAKE-IOS-2"]);
  assert.deepEqual(await storage.get("pool:android"), ["FAKE-AND-1"]);
});

test("a user who has a prize cannot claim with a second code", async () => {
  const { deps, calls, storage, code } = await readyToClaim();
  await hook(deps, press(7, `prize:ios:${code}`));
  const secondCode = await mintFor(deps, "ig-2");
  await hook(deps, message(7, `/start ${secondCode}`));
  assert.ok(lastSent(calls).text.includes("<code>FAKE-IOS-1</code>"));
  await hook(deps, press(7, `prize:ios:${secondCode}`));
  assert.ok(lastSent(calls).text.includes("<code>FAKE-IOS-1</code>"));
  assert.equal((await storage.get(`code:${secondCode}`)).telegramId, null);
  assert.deepEqual(await storage.get("pool:ios"), ["FAKE-IOS-2"]);
});

test("empty pool records nothing", async () => {
  const { deps, calls, storage, code } = await readyToClaim();
  await storage.put("pool:android", []);
  await hook(deps, press(7, `prize:android:${code}`));
  assert.equal(lastSent(calls).text, TEXTS.poolEmpty);
  assert.equal(await storage.get("tg:7"), undefined);
  const record = await storage.get(`code:${code}`);
  assert.equal(record.telegramId, null);
  assert.equal(record.prize, null);
  await hook(deps, press(7, `prize:ios:${code}`));
  assert.ok(lastSent(calls).text.includes("<code>FAKE-IOS-1</code>"));
});

test("leaving the channel before choosing a platform is refused", async () => {
  const { deps, calls, storage, members, code } = await readyToClaim();
  await hook(deps, message(7, `/start ${code}`));
  members.set(7, { status: "left" });
  await hook(deps, press(7, `prize:ios:${code}`));
  assert.equal(lastSent(calls).text, TEXTS.joinFirst);
  assert.equal(await storage.get("tg:7"), undefined);
  assert.deepEqual(await storage.get("pool:ios"), ["FAKE-IOS-1", "FAKE-IOS-2"]);
});

test("prize callback with an unknown code or platform gives nothing", async () => {
  const { deps, calls, storage } = await readyToClaim();
  await hook(deps, press(7, "prize:ios:ZZZZZZZZZZ"));
  assert.equal(lastSent(calls).text, TEXTS.unknownCode);
  const before = sent(calls).length;
  await hook(deps, press(7, "prize:windows:AAAAAAAAAA"));
  assert.equal(sent(calls).length, before);
  assert.equal(await storage.get("tg:7"), undefined);
});

test("group chats are ignored", async () => {
  const { deps, calls, code } = await readyToClaim();
  await hook(deps, message(7, `/start ${code}`, "group"));
  await hook(deps, message(7, `/start ${code}`, "supergroup"));
  await hook(deps, press(7, `prize:ios:${code}`, "group"));
  assert.equal(calls.length, 0);
});

test("a failing telegram call still answers 200", async () => {
  const { deps, code } = await readyToClaim();
  deps.telegram = async () => {
    throw new Error("network");
  };
  const quiet = mock.method(console, "error", () => {});
  const res = await hook(deps, message(7, `/start ${code}`));
  quiet.mock.restore();
  assert.equal(res.status, 200);
});

test("makeTelegram posts JSON to the bot api", async () => {
  const seen = [];
  const fetchFn = async (url, init) => {
    seen.push({ url, init });
    return { json: async () => ({ ok: true, result: 1 }) };
  };
  const telegram = makeTelegram("fake-token", fetchFn);
  const result = await telegram("sendMessage", { chat_id: 1, text: "hi" });
  assert.deepEqual(result, { ok: true, result: 1 });
  assert.equal(seen[0].url, "https://api.telegram.org/botfake-token/sendMessage");
  assert.equal(seen[0].init.method, "POST");
  assert.equal(seen[0].init.headers["Content-Type"], "application/json");
  assert.deepEqual(JSON.parse(seen[0].init.body), { chat_id: 1, text: "hi" });
});

test("worker authenticates then forwards to the single object", async () => {
  const forwarded = [];
  const names = [];
  const env = {
    MINT_SECRET: "fake-mint-secret",
    GIVEAWAY: {
      idFromName: (name) => {
        names.push(name);
        return name;
      },
      get: () => ({
        fetch: async (request) => {
          forwarded.push(request.url);
          return new Response("from object");
        },
      }),
    },
  };
  const bad = await worker.fetch(new Request("https://g.test/mint", { method: "POST" }), env);
  assert.equal(bad.status, 401);
  const missing = await worker.fetch(new Request("https://g.test/other"), env);
  assert.equal(missing.status, 404);
  assert.equal(forwarded.length, 0);
  const good = await worker.fetch(
    new Request("https://g.test/mint", { method: "POST", headers: bearer("fake-mint-secret"), body: "{}" }),
    env,
  );
  assert.equal(await good.text(), "from object");
  assert.deepEqual(names, ["main"]);
});

test("texts are persian and prize texts carry the code as tap-to-copy", () => {
  assert.ok(TEXTS.prize("CODE-1", "https://x.test").includes("<code>CODE-1</code>"));
  assert.ok(TEXTS.alreadyClaimed("CODE-1", "https://x.test").includes("<code>CODE-1</code>"));
  for (const key of ["unknownCode", "needCode", "codeUsed", "joinFirst", "choosePlatform", "poolEmpty"]) {
    assert.match(TEXTS[key], /[؀-ۿ]/);
  }
});

test("a prize already given is not reloaded into the pool", async () => {
  const { deps, code } = await readyToClaim();
  await hook(deps, press(7, `prize:ios:${code}`));
  const reloaded = await loadPool(deps, { ios: ["FAKE-IOS-1", "FAKE-IOS-2"], android: ["FAKE-AND-1"] });
  assert.deepEqual(await reloaded.json(), { ios: 1, android: 1 });
});

test("start accepts the bot-name form and rejects oversized payloads", async () => {
  const { deps, calls, code } = await readyToClaim();
  await hook(deps, message(7, `/start@SomeBot ${code}`));
  assert.equal(lastSent(calls).text, TEXTS.choosePlatform);
  await hook(deps, message(7, `/start ${"A".repeat(3000)}`));
  assert.equal(lastSent(calls).text, TEXTS.needCode);
});

test("webhook route registers the telegram webhook with the secret", async () => {
  const { deps, calls } = setup();
  const denied = await call(deps, "POST", "/webhook", { headers: bearer("wrong") });
  assert.equal(denied.status, 401);
  assert.equal(calls.length, 0);
  const res = await call(deps, "POST", "/webhook", { headers: bearer(deps.env.ADMIN_SECRET) });
  assert.equal(res.status, 200);
  const registered = calls.find((c) => c.method === "setWebhook").payload;
  assert.equal(registered.url, "https://giveaway.test/telegram");
  assert.equal(registered.secret_token, deps.env.TELEGRAM_WEBHOOK_SECRET);
  assert.deepEqual(registered.allowed_updates, ["message", "callback_query"]);
});
