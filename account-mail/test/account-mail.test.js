import assert from "node:assert/strict";
import { createSign, generateKeyPairSync, randomBytes } from "node:crypto";
import { afterEach, beforeEach, test } from "node:test";
import worker, { Quota, resetTokenCache, sendCode, visitor } from "../index.js";
import { mail } from "../template.js";
import { confirmedUser, usersById } from "../users.js";

const { privateKey } = generateKeyPairSync("rsa", { modulusLength: 2048, privateKeyEncoding: { type: "pkcs8", format: "pem" }, publicKeyEncoding: { type: "spki", format: "pem" } });
const signer = generateKeyPairSync("rsa", { modulusLength: 2048 });
const jwk = { ...signer.publicKey.export({ format: "jwk" }), kid: "k1", alg: "RS256" };
const LINK = "https://gheymat-6508d.firebaseapp.com/__/auth/action?mode=resetPassword&oobCode=abc&lang=en";
const realFetch = globalThis.fetch;
const realError = console.error;
const realTimeout = globalThis.setTimeout;
const world = { calls: [], logs: [], waits: [] };

function quota() {
  const objects = new Map();
  return {
    idFromName: (name) => name,
    get: (name) => {
      if (!objects.has(name)) {
        const values = new Map();
        objects.set(name, new Quota({ storage: {
          get: async (key) => values.get(key),
          put: async (key, value) => void values.set(key, value),
          setAlarm: async () => {},
          deleteAll: async () => values.clear(),
        } }));
      }
      return { fetch: (url) => objects.get(name).fetch(new Request(url)) };
    },
    objects,
  };
}

function env(extra) {
  return { PROJECT_ID: "gheymat-6508d", ADDRESS_LIMIT: "5", VISITOR_LIMIT: "20", DAILY_LIMIT: "90", MESSAGE_ACCOUNT_LIMIT: "5", MESSAGE_DAILY_LIMIT: "10", RESEND_API_KEY: "test", FIREBASE_SA_EMAIL: "sa@example.com", FIREBASE_SA_KEY: privateKey, QUOTA: quota(), ...extra };
}

function post(path, body, headers = {}) {
  return new Request(`https://api.gheymatapp.com${path}`, { method: "POST", headers: { "cf-connecting-ip": "192.0.2.1", "content-type": "application/json", ...headers }, body: typeof body === "string" ? body : JSON.stringify(body) });
}

function idToken(extra = {}, key = signer.privateKey) {
  const part = (value) => Buffer.from(JSON.stringify(value)).toString("base64url");
  const claims = { aud: "gheymat-6508d", iss: "https://securetoken.google.com/gheymat-6508d", exp: Date.now() / 1000 + 600, email: "New@Example.com", email_verified: false, ...extra };
  const signed = `${part({ alg: "RS256", kid: "k1" })}.${part(claims)}`;
  return `${signed}.${createSign("RSA-SHA256").update(signed).sign(key).toString("base64url")}`;
}

async function run(request, bindings = env()) {
  const pending = [];
  const response = await worker.fetch(request, bindings, { waitUntil: (work) => pending.push(work) });
  await Promise.all(pending);
  return response;
}

const json = (status, body) => new Response(JSON.stringify(body), { status });
const to = (part) => world.calls.filter((call) => call.url.includes(part));

beforeEach(() => {
  resetTokenCache();
  world.calls = [];
  world.logs = [];
  world.waits = [];
  globalThis.setTimeout = (done, wait) => {
    world.waits.push(wait);
    return realTimeout(done, 0);
  };
  world.resend = () => json(200, { id: "1" });
  world.code = (body) => json(200, body.returnOobLink ? { oobLink: LINK } : { email: body.email });
  console.error = (...parts) => world.logs.push(parts.join(" "));
  globalThis.fetch = async (url, init) => {
    if (url.includes("/jwk/")) return json(200, { keys: [jwk] });
    const body = init.body.startsWith("{") ? JSON.parse(init.body) : init.body;
    world.calls.push({ url, body, headers: init.headers });
    if (url.includes("oauth2")) return json(200, { access_token: "token", expires_in: 3600 });
    if (url.includes("resend")) return world.resend(body);
    return world.code(body);
  };
});

afterEach(() => {
  globalThis.fetch = realFetch;
  console.error = realError;
  globalThis.setTimeout = realTimeout;
});

test("reset sends our design with links to our own page", async () => {
  const response = await run(post("/v1/account/reset", { email: " Someone@Example.com " }));
  assert.equal(response.status, 200);
  const [sent] = to("resend");
  assert.deepEqual(sent.body.to, ["someone@example.com"]);
  assert.ok(sent.headers["user-agent"]);
  assert.equal(sent.body.from, "Gheymat AI <noreply@gheymatapp.com>");
  assert.equal(sent.body.reply_to, "support@gheymatapp.com");
  for (const place of ["", "/fa"]) {
    assert.ok(sent.body.text.includes(`https://gheymatapp.com${place}/account#mode=reset&code=abc`));
    assert.ok(sent.body.html.includes(`href="https://gheymatapp.com${place}/account#mode=reset&#38;code=abc"`));
  }
  assert.ok(!sent.body.text.includes(LINK));
  assert.equal(to("sendOobCode").length, 1);
  assert.deepEqual(world.waits, [1500]);
});

test("an unknown address gets the same answer and no mail", async () => {
  world.code = () => json(400, { error: { message: "EMAIL_NOT_FOUND" } });
  const response = await run(post("/v1/account/reset", { email: "nobody@example.com" }));
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), { ok: true });
  assert.equal(to("resend").length, 0);
  assert.deepEqual(world.waits, [1500]);
});

test("Firebase sends its plain mail when ours fails, and the log has no address", async () => {
  world.resend = () => json(500, {});
  const response = await run(post("/v1/account/reset", { email: "someone@example.com" }));
  assert.equal(response.status, 200);
  assert.equal(to("sendOobCode").at(-1).body.returnOobLink, undefined);
  assert.ok(world.logs.length > 0);
  assert.ok(!world.logs.join().includes("someone@"));
});

test("Firebase sends its plain mail once the daily limit is used", async () => {
  const response = await run(post("/v1/account/reset", { email: "someone@example.com" }), env({ DAILY_LIMIT: "0" }));
  assert.equal(response.status, 200);
  assert.equal(to("resend").length, 0);
  assert.deepEqual(to("sendOobCode").map((call) => call.body.returnOobLink), [true, undefined]);
});

test("Firebase refusing the link is an error, so the app can use its own backup", async () => {
  world.code = () => json(403, { error: { message: "PERMISSION_DENIED" } });
  assert.equal((await run(post("/v1/account/reset", { email: "someone@example.com" }))).status, 502);
  assert.ok(world.logs.join().includes("PERMISSION_DENIED"));
});

test("an address answers the same when both senders fail", async () => {
  world.resend = () => json(500, {});
  world.code = (body) => (body.returnOobLink ? json(200, { oobLink: LINK }) : json(500, {}));
  assert.equal((await run(post("/v1/account/reset", { email: "someone@example.com" }))).status, 200);
});

test("the answer never waits for the email to go out", async () => {
  const started = Promise.withResolvers();
  world.resend = () => {
    started.resolve();
    return new Promise(() => {});
  };
  const pending = [];
  const response = await worker.fetch(post("/v1/account/reset", { email: "someone@example.com" }), env(), { waitUntil: (work) => pending.push(work) });
  assert.equal(response.status, 200);
  assert.equal(pending.length, 1);
  await started.promise;
});

test("an answer without a link sends nothing and uses no quota", async () => {
  world.code = () => json(200, {});
  const bindings = env({ DAILY_LIMIT: "1" });
  await run(post("/v1/account/reset", { email: "nobody@example.com" }), bindings);
  world.code = () => json(200, { oobLink: LINK });
  await run(post("/v1/account/reset", { email: "someone@example.com" }), bindings);
  assert.equal(to("resend").length, 1);
});

test("one IPv6 network counts as one visitor", () => {
  assert.equal(visitor("2001:db8:1:2:3:4:5:6"), visitor("2001:db8:1:2::9"));
  assert.notEqual(visitor("2001:db8:1:2::9"), visitor("2001:db8:1:3::9"));
  assert.equal(visitor("192.0.2.1"), "192.0.2.1");
});

test("one address and one visitor are limited", async () => {
  const address = env({ ADDRESS_LIMIT: "0" });
  assert.equal((await run(post("/v1/account/reset", { email: "someone@example.com" }), address)).status, 429);
  const visitor = env({ VISITOR_LIMIT: "0" });
  assert.equal((await run(post("/v1/account/reset", { email: "someone@example.com" }), visitor)).status, 429);
  assert.equal(world.calls.length, 0);
});

test("a quota opens again after its day", async () => {
  const bindings = env();
  const stub = bindings.QUOTA.get("a");
  assert.equal((await stub.fetch("https://quota/?limit=1")).status, 200);
  assert.equal((await stub.fetch("https://quota/?limit=1")).status, 429);
  await bindings.QUOTA.objects.get("a").alarm();
  assert.equal((await stub.fetch("https://quota/?limit=1")).status, 200);
});

test("verify writes to the address of the token, never to one from the request", async () => {
  const response = await run(post("/v1/account/verify", { idToken: idToken(), email: "other@example.com" }));
  assert.equal(response.status, 200);
  assert.deepEqual(to("resend")[0].body.to, ["new@example.com"]);
  assert.equal(to("sendOobCode")[0].body.requestType, "VERIFY_EMAIL");
});

test("verify refuses forged, expired and foreign tokens", async () => {
  const other = generateKeyPairSync("rsa", { modulusLength: 2048 }).privateKey;
  const tokens = [idToken({}, other), idToken({ exp: 1 }), idToken({ aud: "other" }), idToken({ iss: "https://securetoken.google.com/other" }), "a.b.c", ""];
  for (const token of tokens) assert.equal((await run(post("/v1/account/verify", { idToken: token }))).status, 401);
  assert.equal(to("resend").length, 0);
});

test("verify skips a confirmed address and reports a failed send to the app", async () => {
  assert.equal((await run(post("/v1/account/verify", { idToken: idToken({ email_verified: true }) }))).status, 200);
  assert.equal(to("resend").length, 0);
  world.resend = () => json(500, {});
  assert.equal((await run(post("/v1/account/verify", { idToken: idToken() }))).status, 502);
  assert.equal(to("sendOobCode").length, 1);
});

test("bad requests are refused before anything is sent", async () => {
  const cases = [
    [new Request("https://api.gheymatapp.com/v1/account/reset"), 405],
    [post("/v1/account/other", {}), 404],
    [post("/v1/account/reset", "no json"), 400],
    [post("/v1/account/reset", "null"), 400],
    [post("/v1/account/reset", { email: "a@b.com, c@d.com" }), 400],
    [post("/v1/account/reset", { email: "x\r\nBcc: a@example.com" }), 400],
    [post("/v1/account/verify", {}), 401],
    [post("/v1/account/reset", "x".repeat(9000)), 400],
  ];
  for (const [request, status] of cases) assert.equal((await run(request)).status, status);
  assert.equal((await run(post("/v1/account/reset", {}), env({ RESEND_API_KEY: "" }))).status, 503);
  assert.equal(world.calls.length, 0);
});

test("only the website may call from a browser", async () => {
  const site = { origin: "https://gheymatapp.com" };
  const path = "https://api.gheymatapp.com/v1/account/verify";
  const preflight = await run(new Request(path, { method: "OPTIONS", headers: site }));
  assert.equal(preflight.status, 204);
  assert.equal(preflight.headers.get("access-control-allow-origin"), site.origin);
  assert.equal(preflight.headers.get("access-control-allow-headers"), "content-type");
  const refused = await run(post("/v1/account/verify", { idToken: "x" }, site));
  assert.equal(refused.status, 401);
  assert.equal(refused.headers.get("access-control-allow-origin"), site.origin);
  const other = await run(new Request(path, { method: "OPTIONS", headers: { origin: "https://example.com" } }));
  assert.equal(other.status, 405);
  assert.equal(other.headers.get("access-control-allow-origin"), null);
  assert.equal(world.calls.filter((call) => call.url.includes("resend")).length, 0);
});

test("the mail escapes the address and the link", () => {
  const { html } = mail("reset", "a&b@example.com", 'https://x.test/?a=1&oobCode=%22%3C2');
  assert.ok(html.includes("a&#38;b@example.com"));
  assert.ok(html.includes("#mode=reset&#38;code=%22%3C2"));
  assert.throws(() => mail("reset", "a@example.com", "https://x.test/?a=1"), /link_without_code/);
  assert.ok(mail("verify", "a@example.com", LINK).subject.startsWith("Confirm your email"));
});

test("only a JSON request is read, and others use no quota", async () => {
  const bindings = env();
  for (const path of ["/v1/account/reset", "/v1/account/verify"]) {
    for (const type of ["text/plain", "application/x-www-form-urlencoded", "application/jsonp", ""]) {
      const response = await run(post(path, { email: "someone@example.com" }, { "content-type": type }), bindings);
      assert.equal(response.status, 415);
      assert.deepEqual(await response.json(), { error: "unsupported_type" });
    }
  }
  assert.equal(bindings.QUOTA.objects.size, 0);
  assert.equal(world.calls.length, 0);
  const response = await run(post("/v1/account/reset", { email: "someone@example.com" }, { "content-type": "Application/JSON; charset=utf-8" }), bindings);
  assert.equal(response.status, 200);
});

test("spellings of one mailbox share a quota and mail goes to the address given", async () => {
  const bindings = env({ ADDRESS_LIMIT: "2" });
  const reset = (email) => run(post("/v1/account/reset", { email }), bindings);
  assert.equal((await reset("some.one@gmail.com")).status, 200);
  assert.equal((await reset("someone+news@googlemail.com")).status, 200);
  assert.equal((await reset("s.o.meone@gmail.com")).status, 429);
  assert.deepEqual(to("resend").map((call) => call.body.to[0]), ["some.one@gmail.com", "someone+news@googlemail.com"]);
  assert.equal((await reset("some.one@example.com")).status, 200);
  assert.equal((await reset("someone@example.com")).status, 200);
  assert.equal((await reset("someone+news@example.com")).status, 200);
  assert.equal((await reset("someone+shop@example.com")).status, 429);
});

test("the admin entry reads people in batches and only trusts confirmed emails", async () => {
  const sent = [];
  globalThis.fetch = async (url, init) => {
    if (String(url).includes("oauth2")) return Response.json({ access_token: "t", expires_in: 3600 });
    const body = JSON.parse(init.body);
    sent.push([String(url), body]);
    if (body.localId) return Response.json({ users: body.localId.filter((id) => id !== "gone").map((localId) => ({ localId, email: `${localId}@example.com`, createdAt: "5000" })) });
    return Response.json(body.email[0] === "none@example.com" ? {} : { users: [{ localId: "u1", emailVerified: body.email[0] === "ok@example.com" }] });
  };
  const ids = ["gone", ...Array.from({ length: 100 }, (_, i) => `u${i}`)];
  const people = await usersById(env(), ids);
  assert.equal(Object.keys(people).length, 100);
  assert.deepEqual(people.u3, { email: "u3@example.com", joined: 5 });
  assert.equal(sent.length, 2);
  assert.match(sent[0][0], /accounts:lookup$/);
  assert.equal(await confirmedUser(env(), "ok@example.com"), "u1");
  assert.equal(await confirmedUser(env(), "unconfirmed@example.com"), null);
  assert.equal(await confirmedUser(env(), "none@example.com"), null);
});

test("a code mail carries the code in both languages and says what to do when unasked", async () => {
  assert.deepEqual(await sendCode(env(), "Some.One@example.com", "042137"), { ok: true });
  const [{ body }] = to("resend");
  assert.deepEqual(body.to, ["some.one@example.com"]);
  assert.doesNotMatch(body.subject, /042137/);
  for (const part of [body.html, body.text]) {
    assert.equal(part.split("042137").length, 3);
    assert.match(part, /website dashboard/);
    assert.match(part, /change your password/i);
    assert.match(part, /do not share this code/i);
    assert.match(part, /داشبورد وب‌سایت/);
    assert.doesNotMatch(part, /for your Gheymat (AI )?account|href="[^"]*account#|undefined/);
  }
  assert.equal(to("identitytoolkit").length + to("oauth2").length, 0);
});

test("code mails and reset mails have separate address quotas", async () => {
  const bindings = env({ ADDRESS_LIMIT: "1" });
  assert.deepEqual(await sendCode(bindings, "someone@example.com", "111111"), { ok: true });
  assert.deepEqual(await sendCode(bindings, "Someone+x@example.com", "222222"), { ok: false });
  assert.equal((await run(post("/v1/account/reset", { email: "someone@example.com" }), bindings)).status, 200);
  assert.equal(to("resend").length, 2);
});

test("a code mail that cannot go out answers not ok and logs neither code nor address", async () => {
  assert.deepEqual(await sendCode(env({ DAILY_LIMIT: "0" }), "someone@example.com", "333333"), { ok: false });
  assert.deepEqual(await sendCode(env({ RESEND_API_KEY: undefined }), "someone@example.com", "333333"), { ok: false });
  world.resend = () => json(500, {});
  assert.deepEqual(await sendCode(env(), "someone@example.com", "333333"), { ok: false });
  assert.deepEqual(world.logs, ["code_mail_failed daily_limit", "code_mail_failed resend_500"]);
  assert.equal(to("identitytoolkit").length, 0);
});

test("only an address and a six digit code are mailed", async () => {
  for (const [email, code] of [["not an address", "123456"], ["someone@example.com", "<b>"], ["someone@example.com", "12345"], [undefined, "123456"]]) {
    assert.deepEqual(await sendCode(env(), email, code), { ok: false });
  }
  assert.equal(world.calls.length, 0);
});

const PATH = "/v1/account/message";
const ID = "6F9619FF-8B86-D011-B42D-00C04FC964FF";

function photo(bytes = 64) {
  const data = Buffer.alloc(bytes, 7);
  data.set([0xff, 0xd8, 0xff]);
  return data.toString("base64");
}

function message(extra = {}, claims = {}) {
  return { id: ID, idToken: idToken({ sub: "user-1", ...claims }), kind: "contact", topic: "alerts", message: "  My alert did not ring.\nSince <today> & yesterday.  ", lang: "en", appVersion: "3.0.0", images: [photo()], ...extra };
}

const send = (bindings, extra, claims) => run(post(PATH, message(extra, claims)), bindings);
const answered = async (response) => [response.status, await response.json()];
const quotas = (bindings) => bindings.QUOTA.objects.size;

test("a message goes to support with its photos and the reply goes to the account", async () => {
  const images = [photo(), photo(65), photo(66)];
  const response = await send(env(), { images, to: "other@example.com", email: "other@example.com" });
  assert.deepEqual(await answered(response), [200, { ok: true }]);
  const [sent] = to("resend");
  assert.equal(sent.body.from, "Gheymat AI <noreply@gheymatapp.com>");
  assert.deepEqual(sent.body.to, ["support@gheymatapp.com"]);
  assert.equal(sent.body.reply_to, "New@Example.com");
  assert.equal(sent.body.subject, "Contact us, alerts, 3.0.0");
  assert.deepEqual(sent.body.attachments, images.map((content, index) => ({ filename: `photo-${index + 1}.jpg`, content })));
  assert.equal(sent.body.text, "My alert did not ring.\nSince <today> & yesterday.\n\n---\n\nKind: contact\nTopic: alerts\nLanguage: en\nApp version: 3.0.0\nFrom: New@Example.com\nAddress confirmed: no");
  assert.ok(sent.body.html.includes(">My alert did not ring.\nSince &#60;today&#62; &#38; yesterday.</div>"));
  assert.ok(sent.body.html.includes("Topic: alerts<br>Language: en"));
  assert.ok(sent.headers["idempotency-key"]);
  assert.equal(to("identitytoolkit").length, 0);
});

test("the mail says when the address was confirmed", async () => {
  await send(env(), {}, { email_verified: true });
  const [{ body }] = to("resend");
  assert.ok(body.text.endsWith("From: New@Example.com\nAddress confirmed: yes"));
  assert.ok(body.html.includes("From: New@Example.com<br>Address confirmed: yes"));
});

test("an idea without a topic has its own subject", async () => {
  assert.equal((await send(env(), { kind: "idea", topic: undefined, appVersion: "3.0.0 (45)" })).status, 200);
  const [{ body }] = to("resend");
  assert.equal(body.subject, "Idea from the iPhone app, 3.0.0 (45)");
  assert.ok(body.text.includes("Topic: none"));
});

test("a retry repeats the key and the mail, another message or account does not", async () => {
  const bindings = env();
  await send(bindings);
  await send(bindings, { id: ID.toLowerCase() });
  await send(bindings, { id: "00000000-0000-4000-8000-000000000000" });
  await send(bindings, {}, { sub: "user-2" });
  const [first, retry, other, stranger] = to("resend");
  assert.equal(retry.headers["idempotency-key"], first.headers["idempotency-key"]);
  assert.deepEqual(retry.body, first.body);
  assert.notEqual(other.headers["idempotency-key"], first.headers["idempotency-key"]);
  assert.notEqual(stranger.headers["idempotency-key"], first.headers["idempotency-key"]);
  assert.match(first.headers["idempotency-key"], /^[\w-]{43}$/);
});

test("a message needs a signed-in account with an address", async () => {
  const bindings = env();
  const forged = generateKeyPairSync("rsa", { modulusLength: 2048 }).privateKey;
  for (const token of [undefined, "a.b.c", idToken({ sub: "user-1" }, forged), idToken({ sub: "user-1", exp: 1 }), idToken({ sub: "user-1", email: undefined }), idToken(), idToken({ sub: "user-1", padding: "x".repeat(9000) })]) {
    assert.deepEqual(await answered(await send(bindings, { idToken: token })), [401, { error: "token_invalid" }]);
  }
  assert.equal(quotas(bindings), 1);
  assert.equal(to("resend").length, 0);
});

test("each bad field is refused with its name, uses no message quota and sends nothing", async () => {
  const cases = {
    id_invalid: [{ id: undefined }, { id: "1" }, { id: [ID] }, { id: `${ID}\n` }],
    kind_invalid: [{ kind: "bug" }, { kind: undefined }],
    topic_invalid: [{ topic: "other" }, { topic: "constructor" }, { topic: "alerts\r\nBcc: a@example.com" }],
    message_invalid: [{ message: undefined }, { message: " \n " }, { message: "x".repeat(2001) }, { message: "😀".repeat(2001) }, { message: 1 }],
    lang_invalid: [{ lang: undefined }, { lang: "x".repeat(9) }, { lang: "e\n" }],
    app_version_invalid: [{ appVersion: undefined }, { appVersion: "1".repeat(33) }, { appVersion: "3.0.0\r\nBcc: a@example.com" }, { appVersion: "3.0.0\n" }],
    images_invalid: [
      { images: undefined },
      { images: photo() },
      { images: [] },
      { images: [photo(), photo(), photo(), photo()] },
      { images: [1] },
      { images: [Buffer.from("not a photo").toString("base64")] },
      { images: [`data:image/jpeg;base64,${photo()}`] },
      { images: [`${photo(64).slice(0, 40)}\n\n\n\n${photo(64).slice(40)}`] },
      { images: [`${photo(64).slice(0, 8)}!!!!${photo(64).slice(12)}`] },
      { images: [`${photo(63).slice(0, 8)}====${photo(63).slice(12)}`] },
      { images: [photo(64).slice(0, -1)] },
      { images: [photo(), photo(700_001)] },
    ],
  };
  const bindings = env({ VISITOR_LIMIT: "100" });
  for (const [error, inputs] of Object.entries(cases)) {
    for (const input of inputs) assert.deepEqual(await answered(await send(bindings, input)), [400, { error }], `${error} ${JSON.stringify(input).slice(0, 80)}`);
  }
  assert.equal(quotas(bindings), 1);
  assert.equal(to("resend").length, 0);
});

test("the largest allowed message is accepted, also with escaped slashes", async () => {
  const bytes = randomBytes(700_000);
  bytes.set([0xff, 0xd8, 0xff]);
  const picture = bytes.toString("base64");
  const body = JSON.stringify(message({ message: "ی".repeat(2000), images: Array(3).fill(picture) })).replaceAll("/", "\\/");
  assert.ok(body.length < 3_000_000);
  assert.equal((await run(post(PATH, body, { "content-length": String(Buffer.byteLength(body)) }))).status, 200);
  assert.equal(to("resend")[0].body.attachments[2].content, picture);
});

test("an emoji counts as one character, as in the app", async () => {
  assert.equal((await send(env(), { message: "😀".repeat(2000) })).status, 200);
});

test("only this route takes a large body, and too large is refused before parsing", async () => {
  const bindings = env();
  const large = "x".repeat(3_000_001);
  assert.deepEqual(await answered(await run(post(PATH, "{}", { "content-length": "3000001" }), bindings)), [413, { error: "too_large" }]);
  for (const path of ["/v1/account/reset", "/v1/account/verify"]) {
    assert.equal((await run(post(path, message(), { "content-length": "8193" }), bindings)).status, 413);
    assert.equal((await run(post(path, message({ images: [photo(9000)] })), bindings)).status, 400);
  }
  assert.equal(quotas(bindings), 0);
  assert.deepEqual(await answered(await run(post(PATH, large), bindings)), [413, { error: "too_large" }]);
  assert.equal(quotas(bindings), 1);
  assert.equal(world.calls.length, 0);
});

test("a visitor over the limit is refused before the message body is read", async () => {
  assert.deepEqual(await answered(await run(post(PATH, "not json"), env({ VISITOR_LIMIT: "0" }))), [429, { error: "rate_limited" }]);
});

test("one account sends five messages a day", async () => {
  const bindings = env({ MESSAGE_DAILY_LIMIT: "6" });
  for (let round = 0; round < 5; round++) assert.equal((await send(bindings)).status, 200);
  assert.deepEqual(await answered(await send(bindings)), [429, { error: "rate_limited" }]);
  assert.equal((await send(bindings, {}, { sub: "user-2" })).status, 200);
  assert.equal(to("resend").length, 6);
});

test("all accounts together send ten messages a day", async () => {
  const bindings = env();
  for (let round = 0; round < 10; round++) assert.equal((await send(bindings, {}, { sub: `user-${round % 3}` })).status, 200);
  assert.deepEqual(await answered(await send(bindings, {}, { sub: "user-9" })), [429, { error: "rate_limited" }]);
  assert.equal(to("resend").length, 10);
});

test("account mail still goes out when the message quota is used up", async () => {
  const bindings = env({ MESSAGE_DAILY_LIMIT: "1", DAILY_LIMIT: "1" });
  assert.equal((await send(bindings)).status, 200);
  assert.equal((await send(bindings)).status, 429);
  assert.equal((await run(post("/v1/account/reset", { email: "someone@example.com" }), bindings)).status, 200);
  assert.equal(to("resend").length, 2);
});

test("the visitor limit also holds for messages", async () => {
  assert.equal((await send(env({ VISITOR_LIMIT: "0" }))).status, 429);
  assert.equal(to("resend").length, 0);
});

test("a message Resend refuses is reported to the app, and the log holds nothing of it", async () => {
  for (const status of [409, 422, 500]) {
    world.resend = () => json(status, { message: "new@example.com" });
    assert.deepEqual(await answered(await send(env())), [502, { error: "send_failed" }]);
  }
  assert.deepEqual(world.logs, ["request_failed resend_409", "request_failed resend_422", "request_failed resend_500"]);
});
