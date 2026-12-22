const CODE_LENGTH = 10;
const CODE_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz";
const BARE_CODE = new RegExp(`^[${CODE_ALPHABET}]{${CODE_LENGTH}}$`);
const PLATFORMS = ["ios", "android"];
const MEMBER_STATUSES = new Set(["creator", "administrator", "member"]);
const TELEGRAM_API = "https://api.telegram.org";
const encoder = new TextEncoder();

export const TEXTS = {
  unknownCode: "این کد معتبر نیست. لینک رو دوباره از دایرکت اینستاگرام Gheymat AI (@gheymat.app) باز کن.",
  needCode: "سلام! برای گرفتن جایزه از لینکی که تو دایرکت اینستاگرام Gheymat AI (@gheymat.app) برات اومده وارد شو.",
  codeUsed: "این کد قبلاً با یک اکانت تلگرام دیگه استفاده شده. هر نفر فقط یک جایزه می‌گیره.",
  joinFirst: "اول باید عضو کانال Gheymat AI بشی. بعدش دکمه «عضو شدم» رو بزن.",
  choosePlatform: "عضویتت تایید شد. گوشیت چیه؟ یکی رو انتخاب کن تا کد جایزه رو بگیری.",
  poolEmpty: "متأسفانه کدهای جایزه این گوشی تموم شده. ممنون که همراه Gheymat AI هستی.",
  prize: (prize, link) => `کد جایزه‌ت اینه:\n<code>${prize}</code>\nاز این لینک فعالش کن:\n${link}`,
  alreadyClaimed: (prize, link) => `جایزه‌ت رو قبلاً گرفتی. کدت اینه:\n<code>${prize}</code>\n${link}`,
  joinButton: "عضویت در کانال",
  checkButton: "عضو شدم",
  iosButton: "آیفون",
  androidButton: "اندروید",
};

export function generateCode(fill = (bytes) => crypto.getRandomValues(bytes)) {
  const limit = 256 - (256 % CODE_ALPHABET.length);
  let code = "";
  while (code.length < CODE_LENGTH) {
    for (const byte of fill(new Uint8Array(CODE_LENGTH))) {
      if (code.length < CODE_LENGTH && byte < limit) code += CODE_ALPHABET[byte % CODE_ALPHABET.length];
    }
  }
  return code;
}

export function safeEqual(given, expected) {
  const a = encoder.encode(String(given));
  const b = encoder.encode(String(expected));
  let difference = a.length ^ b.length;
  for (let i = 0; i < Math.max(a.length, b.length); i++) difference |= (a[i] ?? 0) ^ (b[i] ?? 0);
  return difference === 0;
}

const matches = (given, expected) => Boolean(expected) && safeEqual(given, expected);

const bearer = (secretName) => (request, env) => {
  const header = request.headers.get("Authorization") ?? "";
  return header.startsWith("Bearer ") && matches(header.slice(7), env[secretName]);
};

const webhookSecret = (request, env) =>
  matches(request.headers.get("X-Telegram-Bot-Api-Secret-Token") ?? "", env.TELEGRAM_WEBHOOK_SECRET);

const GUARDS = {
  "POST /mint": bearer("MINT_SECRET"),
  "POST /pool": bearer("ADMIN_SECRET"),
  "GET /pool": bearer("ADMIN_SECRET"),
  "POST /webhook": bearer("ADMIN_SECRET"),
  "POST /telegram": webhookSecret,
};

const routeKey = (request) => `${request.method} ${new URL(request.url).pathname}`;

export function authorize(request, env) {
  const guard = GUARDS[routeKey(request)];
  if (!guard) return 404;
  return guard(request, env) ? 200 : 401;
}

export function makeTelegram(token, fetchFn) {
  return async (method, payload) => {
    const res = await fetchFn(`${TELEGRAM_API}/bot${token}/${method}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const body = await res.json();
    if (body.ok !== true) console.error(`${method} failed: ${body.description}`);
    return body;
  };
}

async function freshCode(storage, makeCode) {
  const code = makeCode();
  return (await storage.get(`code:${code}`)) ? freshCode(storage, makeCode) : code;
}

export async function mintCode(storage, igId, makeCode = generateCode) {
  const existing = await storage.get(`ig:${igId}`);
  if (existing) return existing;
  const code = await freshCode(storage, makeCode);
  await storage.put({
    [`ig:${igId}`]: code,
    [`code:${code}`]: { igId, telegramId: null, prize: null, platform: null },
  });
  return code;
}

export async function poolCounts(storage) {
  const entries = await Promise.all(
    PLATFORMS.map(async (platform) => [platform, ((await storage.get(`pool:${platform}`)) ?? []).length]),
  );
  return Object.fromEntries(entries);
}

const STORAGE_READ_LIMIT = 128;

export async function addPrizes(storage, additions) {
  const entries = {};
  for (const platform of PLATFORMS) {
    const current = (await storage.get(`pool:${platform}`)) ?? [];
    const added = (additions[platform] ?? []).map((prize) => prize.trim());
    const keys = added.map((prize) => `given:${prize}`);
    const given = new Set();
    for (let start = 0; start < keys.length; start += STORAGE_READ_LIMIT) {
      for (const key of (await storage.get(keys.slice(start, start + STORAGE_READ_LIMIT))).keys()) given.add(key);
    }
    const fresh = added.filter((prize) => !given.has(`given:${prize}`));
    entries[`pool:${platform}`] = [...new Set([...current, ...fresh])];
  }
  await storage.put(entries);
  return poolCounts(storage);
}

export async function inspectCode(storage, telegramId, code) {
  const record = await storage.get(`code:${code}`);
  if (!record) return { status: "unknown" };
  const owned = await storage.get(`tg:${telegramId}`);
  if (owned) return { status: "already", record: await storage.get(`code:${owned}`) };
  if (record.telegramId !== null) return { status: "used" };
  return { status: "ok", record };
}

export async function claimPrize(storage, telegramId, code, platform) {
  const inspected = await inspectCode(storage, telegramId, code);
  if (inspected.status !== "ok") return inspected;
  const poolKey = `pool:${platform}`;
  const [prize, ...rest] = (await storage.get(poolKey)) ?? [];
  if (prize === undefined) return { status: "empty" };
  const record = { ...inspected.record, telegramId, prize, platform };
  await storage.put({
    [poolKey]: rest,
    [`code:${code}`]: record,
    [`tg:${telegramId}`]: code,
    [`given:${prize}`]: code,
  });
  return { status: "ok", record };
}

export function isMember(member) {
  if (!member) return false;
  return MEMBER_STATUSES.has(member.status) || (member.status === "restricted" && member.is_member === true);
}

async function userIsMember({ telegram, env }, userId) {
  try {
    const res = await telegram("getChatMember", { chat_id: env.CHANNEL, user_id: userId });
    return res.ok === true && isMember(res.result);
  } catch {
    return false;
  }
}

const send = ({ telegram }, chatId, text, extra = {}) =>
  telegram("sendMessage", { chat_id: chatId, text, ...extra });

function redeemLink(env, platform, prize) {
  if (platform === "ios") {
    return `https://apps.apple.com/redeem?ctx=offercodes&id=${env.APP_STORE_ID}&code=${encodeURIComponent(prize)}`;
  }
  return `https://play.google.com/redeem?code=${encodeURIComponent(prize)}`;
}

const escapeHtml = (text) => text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

const sendPrize = (deps, chatId, textKey, record) =>
  send(
    deps,
    chatId,
    TEXTS[textKey](escapeHtml(record.prize), escapeHtml(redeemLink(deps.env, record.platform, record.prize))),
    { parse_mode: "HTML" },
  );

const sendJoinFirst = (deps, chatId, code) =>
  send(deps, chatId, TEXTS.joinFirst, {
    reply_markup: {
      inline_keyboard: [
        [{ text: TEXTS.joinButton, url: deps.env.CHANNEL_URL }],
        [{ text: TEXTS.checkButton, callback_data: `check:${code}` }],
      ],
    },
  });

const sendChoosePlatform = (deps, chatId, code) =>
  send(deps, chatId, TEXTS.choosePlatform, {
    reply_markup: {
      inline_keyboard: [
        [
          { text: TEXTS.iosButton, callback_data: `prize:ios:${code}` },
          { text: TEXTS.androidButton, callback_data: `prize:android:${code}` },
        ],
      ],
    },
  });

const REFUSALS = {
  unknown: (deps, chatId) => send(deps, chatId, TEXTS.unknownCode),
  used: (deps, chatId) => send(deps, chatId, TEXTS.codeUsed),
  empty: (deps, chatId) => send(deps, chatId, TEXTS.poolEmpty),
  already: (deps, chatId, result) => sendPrize(deps, chatId, "alreadyClaimed", result.record),
};

async function startFlow(deps, chatId, userId, code) {
  const result = await inspectCode(deps.storage, userId, code);
  if (result.status !== "ok") return REFUSALS[result.status](deps, chatId, result);
  if (!(await userIsMember(deps, userId))) return sendJoinFirst(deps, chatId, code);
  return sendChoosePlatform(deps, chatId, code);
}

async function prizeFlow(deps, chatId, userId, platform, code) {
  if (!PLATFORMS.includes(platform)) return;
  if (!(await userIsMember(deps, userId))) return sendJoinFirst(deps, chatId, code);
  const result = await claimPrize(deps.storage, userId, code, platform);
  if (result.status !== "ok") return REFUSALS[result.status](deps, chatId, result);
  return sendPrize(deps, chatId, "prize", result.record);
}

function startPayload(text) {
  const [command, ...rest] = text.trim().split(/\s+/);
  const candidate = command.split("@")[0] === "/start" ? rest[0] ?? "" : rest.length === 0 ? command : "";
  return BARE_CODE.test(candidate) ? candidate : "";
}

async function handleMessage(deps, message) {
  if (message.chat?.type !== "private" || typeof message.text !== "string") return;
  const code = startPayload(message.text);
  if (!code) return send(deps, message.chat.id, TEXTS.needCode);
  return startFlow(deps, message.chat.id, message.from.id, code);
}

async function runCallback(deps, chatId, userId, data) {
  const [kind, first, second] = data.split(":");
  if (kind === "check") return startFlow(deps, chatId, userId, first);
  if (kind === "prize") return prizeFlow(deps, chatId, userId, first, second);
}

async function handleCallback(deps, query) {
  const chat = query.message?.chat;
  if (chat?.type !== "private" || typeof query.data !== "string") return;
  try {
    await runCallback(deps, chat.id, query.from.id, query.data);
  } finally {
    await deps.telegram("answerCallbackQuery", { callback_query_id: query.id });
  }
}

export async function handleUpdate(deps, update) {
  const { message, callback_query: query } = update ?? {};
  if (query) return handleCallback(deps, query);
  if (message) return handleMessage(deps, message);
}

const json = (body, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

const readJson = async (request) => {
  try {
    return await request.json();
  } catch {
    return null;
  }
};

async function mintRoute({ storage, env, makeCode }, request) {
  const body = await readJson(request);
  const igId = typeof body?.ig_id === "string" ? body.ig_id.trim() : "";
  if (!igId) return json({ error: "ig_id required" }, 400);
  const code = await mintCode(storage, igId, makeCode);
  return json({ code, link: `https://t.me/${env.BOT_USERNAME}?start=${code}` });
}

const validPrizes = (body) =>
  Boolean(body) &&
  PLATFORMS.every(
    (platform) =>
      body[platform] === undefined ||
      (Array.isArray(body[platform]) && body[platform].every((prize) => typeof prize === "string" && prize.trim())),
  );

async function addPoolRoute({ storage }, request) {
  const body = await readJson(request);
  if (!validPrizes(body)) return json({ error: "ios and android must be arrays of strings" }, 400);
  return json(await addPrizes(storage, body));
}

async function poolRoute({ storage }) {
  const given = (await storage.list({ prefix: "tg:" })).size;
  return json({ ...(await poolCounts(storage)), given });
}

async function telegramRoute(deps, request) {
  try {
    await handleUpdate(deps, await request.json());
  } catch (error) {
    console.error(error.message);
  }
  return new Response(null, { status: 200 });
}

async function webhookRoute({ telegram, env }, request) {
  const result = await telegram("setWebhook", {
    url: `${new URL(request.url).origin}/telegram`,
    secret_token: env.TELEGRAM_WEBHOOK_SECRET,
    allowed_updates: ["message", "callback_query"],
  });
  return json({ ok: result.ok === true }, result.ok === true ? 200 : 502);
}

const ROUTES = {
  "POST /mint": mintRoute,
  "POST /pool": addPoolRoute,
  "GET /pool": poolRoute,
  "POST /webhook": webhookRoute,
  "POST /telegram": telegramRoute,
};

export function dispatch(deps, request) {
  const route = ROUTES[routeKey(request)];
  return route ? route(deps, request) : new Response(null, { status: 404 });
}

export class Giveaway {
  constructor(state, env) {
    this.storage = state.storage;
    this.env = env;
  }

  fetch(request) {
    return dispatch(
      {
        storage: this.storage,
        env: this.env,
        telegram: makeTelegram(this.env.TELEGRAM_TOKEN, fetch),
        makeCode: generateCode,
      },
      request,
    );
  }
}

export default {
  async fetch(request, env) {
    const status = authorize(request, env);
    if (status !== 200) return new Response(null, { status });
    return env.GIVEAWAY.get(env.GIVEAWAY.idFromName("main")).fetch(request);
  },
};
