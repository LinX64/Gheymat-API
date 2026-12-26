import { hmac } from "@noble/hashes/hmac.js";
import { sha1 } from "@noble/hashes/legacy.js";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AdminApi } from "../src/admin-entry";
import { changeCustomer } from "../src/admin";
import { GoogleKeys } from "../src/firebase";
import { handle } from "../src/index";
import { type fakeNamespace, makeDeps, makeEnv, NOW, stubFetch } from "./helpers";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const PROJECT = "gheymat-6508d";
const ORIGIN = "https://gheymatapp.com";
const EMAIL = "a@example.com";
const ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";
const HOUR = 60 * 60 * 1000;
const b64 = (value: string | Uint8Array) => Buffer.from(value).toString("base64url");

function totp(secret: string, now: number, offset = 0): string {
  const bits = [...secret].map((letter) => ALPHABET.indexOf(letter).toString(2).padStart(5, "0")).join("");
  const key = Buffer.from((bits.match(/.{8}/g) ?? []).map((byte) => Number.parseInt(byte, 2)));
  const counter = Buffer.alloc(8);
  counter.writeBigUInt64BE(BigInt(Math.floor(now / 30_000) + offset));
  const mac = Buffer.from(hmac(sha1, key, counter));
  return String((mac.readUInt32BE(mac[19] & 15) & 0x7fffffff) % 1_000_000).padStart(6, "0");
}

const wrongFor = (secret: string, now: number) => {
  const right = [-1, 0, 1].map((offset) => totp(secret, now, offset));
  return ["000000", "111111", "222222", "333333"].find((code) => !right.includes(code)) as string;
};

async function setup(overrides: Record<string, unknown> = {}) {
  const pair = (await crypto.subtle.generateKey(
    { name: "RSASSA-PKCS1-v1_5", modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: "SHA-256" },
    true,
    ["sign", "verify"],
  )) as CryptoKeyPair;
  const jwk = { ...((await crypto.subtle.exportKey("jwk", pair.publicKey)) as JsonWebKey), kid: "k1", alg: "RS256", use: "sig" };
  const sent: { email: string; code: string }[] = [];
  const mail = { up: true };
  const env = makeEnv({
    ACCOUNTS: "on",
    FIREBASE_PROJECT: PROJECT,
    TWO_STEP: "on",
    MAIL: {
      send: async (email: string, code: string) => {
        sent.push({ email, code });
        return { ok: mail.up };
      },
    },
    ...overrides,
  });
  const deps = { ...makeDeps(), keys: new GoogleKeys(async () => new Response(JSON.stringify({ keys: [jwk] }), { headers: { "cache-control": "max-age=3600" } })) };
  const stripeCalls = stubFetch([(url) => (url.includes("/v1/checkout/sessions") ? new Response(JSON.stringify({ id: "cs_test_abcdefgh", url: "https://checkout.stripe.test/c" })) : null)]);

  async function token(uid: string, email: string) {
    const at = Math.floor(deps.clock.t / 1000) - 10;
    const claims = { aud: PROJECT, iss: `https://securetoken.google.com/${PROJECT}`, sub: uid, email, email_verified: true, iat: at, auth_time: at, exp: at + 3000 };
    const input = `${b64(JSON.stringify({ alg: "RS256", kid: "k1" }))}.${b64(JSON.stringify(claims))}`;
    const sig = await crypto.subtle.sign("RSASSA-PKCS1-v1_5", pair.privateKey, new TextEncoder().encode(input));
    return `${input}.${b64(new Uint8Array(sig))}`;
  }

  async function call(method: string, path: string, options: { uid?: string; body?: unknown; proof?: string; ip?: string } = {}) {
    const uid = options.uid ?? "uid-1";
    const headers: Record<string, string> = {
      origin: ORIGIN,
      "cf-connecting-ip": options.ip ?? "203.0.113.4",
      authorization: `Bearer ${await token(uid, uid === "uid-1" ? EMAIL : `${uid}@example.com`)}`,
    };
    if (options.proof) headers["x-gheymat-proof"] = options.proof;
    const body = options.body === undefined ? undefined : JSON.stringify(options.body);
    const res = await handle(new Request(`https://data.test/v1${path}`, { method, headers, body }), env, deps);
    return [res.status, (await res.json()) as Record<string, any>] as const;
  }

  const post = (route: string, body: unknown, options: { uid?: string; ip?: string } = {}) => call("POST", `/account/2fa/${route}`, { ...options, body });
  const trial = (uid = "uid-1") => call("POST", "/account/trial", { uid });

  async function enrol(uid = "uid-1") {
    await trial(uid);
    expect(await post("start", {}, { uid })).toEqual([200, { ok: true }]);
    const [, { secret }] = await post("key", { mail: sent.at(-1)?.code }, { uid });
    const [status, done] = await post("confirm", { code: totp(secret, deps.clock.t), secret }, { uid });
    expect(status).toBe(200);
    deps.clock.t += 60_000;
    return { secret: secret as string, proof: done.proof as string, recovery: done.recovery as string };
  }

  const store = (uid = "uid-1") => (env.CLAIM as ReturnType<typeof fakeNamespace>).stores.get(`acct:${uid}`) as Map<string, any>;
  const code = (secret: string, offset = 0) => totp(secret, deps.clock.t, offset);
  return { env, deps, sent, mail, stripeCalls, call, post, trial, enrol, store, code };
}

describe("enrolment", () => {
  it("mails a code, hands out the secret once it is right and stores only hashes", async () => {
    const s = await setup();
    await s.trial();
    expect(await s.post("start", {})).toEqual([200, { ok: true }]);
    expect(s.sent).toEqual([{ email: EMAIL, code: expect.stringMatching(/^\d{6}$/) }]);
    const [status, made] = await s.post("key", { mail: s.sent[0].code });
    expect(status).toBe(200);
    expect(made.secret).toMatch(/^[A-Z2-7]{32}$/);
    expect(made.uri).toBe(`otpauth://totp/Gheymat%20AI:a%40example.com?secret=${made.secret}&issuer=Gheymat%20AI`);
    const [confirmed, done] = await s.post("confirm", { code: s.code(made.secret), secret: made.secret });
    expect([confirmed, done]).toEqual([200, { proof: expect.stringMatching(/^[0-9a-f]{64}$/), until: NOW + 12 * HOUR, recovery: expect.stringMatching(/^([A-Z2-7]{4}-){3}[A-Z2-7]{4}$/) }]);
    const saved = s.store().get("twoStep");
    expect(saved.email).toBe(EMAIL);
    expect(JSON.stringify(saved)).not.toContain(done.proof);
    expect(JSON.stringify(saved)).not.toContain(done.recovery.replaceAll("-", ""));
    expect(s.store().has("twoStepNew")).toBe(false);
    expect((await s.call("GET", "/account", { proof: done.proof }))[1].twoStep).toBe(true);
  });

  it("is refused while off, without a key, when on already, after 3 mails and when the mail fails", async () => {
    const off = await setup({ TWO_STEP: "off" });
    await off.trial();
    expect(await off.post("start", {})).toEqual([404, { error: "not_found" }]);
    const s = await setup();
    expect(await s.post("start", {})).toEqual([409, { error: "no_key" }]);
    await s.trial();
    s.mail.up = false;
    expect(await s.post("start", {})).toEqual([503, { error: "data_unavailable" }]);
    s.env.MAIL.send = async () => {
      throw new Error("down");
    };
    expect(await s.post("start", {})).toEqual([503, { error: "data_unavailable" }]);
    expect((await s.post("start", {}))[0]).toBe(503);
    expect(await s.post("start", {})).toEqual([429, { error: "too_many_requests" }]);
    const on = await setup();
    await on.enrol();
    expect(await on.post("start", {})).toEqual([409, { error: "already_on" }]);
  });

  it("refuses key and confirm in every wrong order", async () => {
    const s = await setup();
    await s.trial();
    expect(await s.post("key", { mail: "123456" })).toEqual([409, { error: "expired" }]);
    expect(await s.post("confirm", { code: "123456" })).toEqual([409, { error: "expired" }]);
    await s.post("start", {});
    expect(await s.post("confirm", { code: "123456" })).toEqual([409, { error: "expired" }]);
    const [, made] = await s.post("key", { mail: s.sent[0].code });
    expect(await s.post("key", { mail: s.sent[0].code })).toEqual([409, { error: "expired" }]);
    s.deps.clock.t += 10 * 60 * 1000;
    expect(await s.post("confirm", { code: s.code(made.secret), secret: made.secret })).toEqual([409, { error: "expired" }]);
    expect(s.store().has("twoStep")).toBe(false);
  });

  it("leaves nothing usable behind when the mail fails or the account closes meanwhile", async () => {
    const s = await setup();
    await s.trial();
    s.mail.up = false;
    expect((await s.post("start", {}))[0]).toBe(503);
    expect(await s.post("key", { mail: s.sent[0].code })).toEqual([409, { error: "expired" }]);
    s.env.MAIL.send = async () => {
      s.store().delete("account");
      return { ok: true };
    };
    expect(await s.post("start", {})).toEqual([409, { error: "no_key" }]);
    expect(s.store().has("twoStepNew")).toBe(false);
  });

  it("deletes an abandoned setup by alarm and leaves the active one", async () => {
    const s = await setup();
    const { recovery } = await s.enrol();
    await s.post("recover", { recovery });
    const claims = s.env.CLAIM as ReturnType<typeof fakeNamespace>;
    expect(claims.alarms.get("acct:uid-1")).toBe(s.deps.clock.t + 10 * 60 * 1000);
    await claims.objs.get("acct:uid-1")?.alarm?.();
    expect(s.store().has("twoStepNew")).toBe(false);
    expect(s.store().has("twoStep")).toBe(true);
    expect(s.store().has("account")).toBe(true);
  });

  it("keeps a setup that was stored while an older alarm was waiting", async () => {
    const s = await setup();
    await s.trial();
    await s.post("start", {});
    const claims = s.env.CLAIM as ReturnType<typeof fakeNamespace>;
    const until = claims.alarms.get("acct:uid-1") ?? 0;
    const older = claims.objs.get("acct:uid-1")?.alarm?.();
    claims.alarms.set("acct:uid-1", until);
    await older;
    expect(s.store().has("twoStepNew")).toBe(true);
    await claims.objs.get("acct:uid-1")?.alarm?.();
    expect(s.store().has("twoStepNew")).toBe(false);
  });

  it("drops the pending setup after 5 wrong tries of the mail or the app code", async () => {
    const s = await setup();
    await s.trial();
    await s.post("start", {});
    const right = s.sent[0].code;
    const wrong = right === "000000" ? "111111" : "000000";
    for (let i = 0; i < 5; i++) expect(await s.post("key", { mail: wrong })).toEqual([403, { error: "wrong_code" }]);
    expect(await s.post("key", { mail: right })).toEqual([409, { error: "expired" }]);
    await s.post("start", {});
    const [, made] = await s.post("key", { mail: s.sent[1].code });
    for (let i = 0; i < 5; i++) expect(await s.post("confirm", { code: wrongFor(made.secret, s.deps.clock.t), secret: made.secret })).toEqual([403, { error: "wrong_code" }]);
    expect(await s.post("confirm", { code: s.code(made.secret), secret: made.secret })).toEqual([409, { error: "expired" }]);
  });
});

const routes = [
  ["GET", "/account"],
  ["DELETE", "/account"],
  ["POST", "/account/trial"],
  ["POST", "/account/key"],
  ["POST", "/account/link"],
  ["PUT", "/account/ips"],
  ["POST", "/account/billing"],
  ["GET", "/account/nothing"],
] as const;
const checkout = { email: EMAIL, tier: "pro", nonce: "A".repeat(43) };

describe("the gate", () => {
  it("refuses every account route and checkout without a live proof of this account, telling nothing else", async () => {
    const s = await setup();
    const { proof } = await s.enrol();
    const other = await s.enrol("uid-2");
    const before = [...s.env.KEYS.data];
    const account = JSON.stringify(s.store().get("account"));
    for (const bad of [undefined, "0".repeat(64), "nonsense", other.proof]) {
      for (const [method, path] of routes) {
        const body = method === "GET" ? undefined : {};
        expect([path, ...(await s.call(method, path, { proof: bad, body }))]).toEqual([path, 403, { error: "code_needed" }]);
      }
      expect(await s.call("POST", "/checkout", { proof: bad, body: checkout })).toEqual([403, { error: "code_needed" }]);
    }
    expect([...s.env.KEYS.data]).toEqual(before);
    expect(JSON.stringify(s.store().get("account"))).toBe(account);
    expect(s.stripeCalls.filter((c) => c.url.includes("stripe"))).toEqual([]);
    expect((await s.call("GET", "/account", { proof }))[0]).toBe(200);
    expect((await s.call("POST", "/checkout", { proof, body: checkout }))[0]).toBe(200);
  });

  it("expires a proof after 12 hours and keeps the newest 10", async () => {
    const s = await setup();
    const { secret, proof } = await s.enrol();
    s.deps.clock.t = NOW + 12 * HOUR - 1;
    expect((await s.call("GET", "/account", { proof }))[0]).toBe(200);
    s.deps.clock.t = NOW + 12 * HOUR;
    expect((await s.call("GET", "/account", { proof }))[0]).toBe(403);
    const proofs: string[] = [];
    for (let i = 0; i < 11; i++) {
      s.deps.clock.t += 30_000;
      proofs.push((await s.post("check", { code: s.code(secret) }))[1].proof);
    }
    expect((await s.call("GET", "/account", { proof: proofs[0] }))[0]).toBe(403);
    expect((await s.call("GET", "/account", { proof: proofs[1] }))[0]).toBe(200);
  });

  it("answers 503 and lets nothing through when the lookup fails", async () => {
    const s = await setup();
    const { proof } = await s.enrol();
    const get = s.env.CLAIM.get.bind(s.env.CLAIM);
    s.env.CLAIM.get = ((id: DurableObjectId) => {
      const stub = get(id);
      return { fetch: (url: string, init: RequestInit) => (url.endsWith("/two-step") ? Promise.reject(new Error("down")) : stub.fetch(url, init)) };
    }) as typeof s.env.CLAIM.get;
    expect(await s.call("GET", "/account", { proof })).toEqual([503, { error: "data_unavailable" }]);
    expect(await s.call("POST", "/account/key", { proof, body: {} })).toEqual([503, { error: "data_unavailable" }]);
    expect(await s.call("POST", "/checkout", { proof, body: checkout })).toEqual([503, { error: "data_unavailable" }]);
    s.env.CLAIM.get = ((id: DurableObjectId) => {
      const stub = get(id);
      return { fetch: (url: string, init: RequestInit) => (url.endsWith("/two-step") ? Promise.resolve(new Response("x", { status: 500 })) : stub.fetch(url, init)) };
    }) as typeof s.env.CLAIM.get;
    expect((await s.call("GET", "/account", { proof }))[0]).toBe(503);
  });

  it("changes nothing but the twoStep field while two-step is off, and needs no proof", async () => {
    const s = await setup({ TWO_STEP: "off" });
    await s.trial();
    const [, off] = await s.call("GET", "/account");
    s.env.TWO_STEP = "on";
    const [, offered] = await s.call("GET", "/account", { proof: "0".repeat(64) });
    expect(off.twoStep).toBeNull();
    expect(offered).toEqual({ ...off, twoStep: false });
    expect((await s.call("GET", "/account", { uid: "uid-9" }))[1].twoStep).toBeNull();
    expect((await s.call("PUT", "/account/ips", { body: { ips: [] } }))[1].twoStep).toBe(false);
  });

  it("keeps working for enrolled people after TWO_STEP is switched off", async () => {
    const s = await setup();
    const { secret, proof } = await s.enrol();
    s.env.TWO_STEP = "off";
    expect((await s.call("GET", "/account"))[0]).toBe(403);
    expect((await s.call("GET", "/account", { proof }))[1].twoStep).toBe(true);
    expect((await s.post("check", { code: s.code(secret) }))[0]).toBe(200);
  });

  it("allows the proof header from the website", async () => {
    const s = await setup();
    for (const path of ["/account", "/checkout"]) {
      const res = await handle(new Request(`https://data.test/v1${path}`, { method: "OPTIONS", headers: { origin: ORIGIN } }), s.env, s.deps);
      expect(res.headers.get("access-control-allow-headers")).toBe("authorization, content-type, x-gheymat-proof");
    }
  });
});

describe("codes", () => {
  it("uses a step once, also in parallel, and accepts one step either side", async () => {
    const s = await setup();
    const { secret } = await s.enrol();
    const code = s.code(secret);
    const answers = await Promise.all([0, 1, 2, 3].map(() => s.post("check", { code })));
    expect(answers.map(([status]) => status).sort()).toEqual([200, 409, 409, 409]);
    expect(await s.post("check", { code })).toEqual([409, { error: "code_used" }]);
    expect(await s.post("check", { code: s.code(secret, -1) })).toEqual([409, { error: "code_used" }]);
    expect((await s.post("check", { code: s.code(secret, 1) }))[0]).toBe(200);
    expect(s.store().get("twoStep").wrong).toEqual([]);
  });

  it("locks a visitor after 5 wrong codes, leaving proofs and recovery alone", async () => {
    const s = await setup();
    const { secret, proof, recovery } = await s.enrol();
    const at = s.deps.clock.t;
    const wrong = wrongFor(secret, at);
    const answers = await Promise.all(Array.from({ length: 12 }, (_, i) => s.post(i % 2 ? "off" : "check", { code: wrong })));
    expect(answers.filter(([status]) => status === 403)).toHaveLength(5);
    expect(answers.filter(([status]) => status === 429)).toHaveLength(7);
    expect(await s.post("check", { code: s.code(secret) })).toEqual([429, { error: "locked", until: at + 15 * 60 * 1000 }]);
    expect(await s.post("off", { code: s.code(secret) })).toEqual([429, { error: "locked", until: at + 15 * 60 * 1000 }]);
    expect(s.store().get("twoStep").wrong).toHaveLength(5);
    expect((await s.call("GET", "/account", { proof }))[0]).toBe(200);
    expect((await s.post("recover", { recovery }))[0]).toBe(200);
    expect((await s.post("check", { code: s.code(secret) }, { ip: "198.51.100.7" }))[0]).toBe(200);
    s.deps.clock.t = at + 15 * 60 * 1000;
    expect((await s.post("check", { code: s.code(secret) }))[0]).toBe(200);
  });

  it("locks everyone after 10 wrong codes in an hour", async () => {
    const s = await setup();
    const { secret } = await s.enrol();
    const at = s.deps.clock.t;
    const answers = await Promise.all(Array.from({ length: 14 }, (_, i) => s.post("check", { code: wrongFor(secret, at) }, { ip: `198.51.100.${i}` })));
    expect(answers.filter(([status]) => status === 403)).toHaveLength(10);
    expect(await s.post("check", { code: s.code(secret) }, { ip: "192.0.2.1" })).toEqual([429, { error: "locked", until: at + HOUR }]);
    s.deps.clock.t = at + HOUR;
    expect((await s.post("check", { code: s.code(secret) }))[0]).toBe(200);
  });

  it("turns off with a code and answers not_on afterwards", async () => {
    const s = await setup();
    const { secret, recovery } = await s.enrol();
    await s.post("recover", { recovery });
    expect(await s.post("off", { code: s.code(secret) })).toEqual([200, { ok: true }]);
    expect([s.store().has("twoStep"), s.store().has("twoStepNew")]).toEqual([false, false]);
    for (const route of ["check", "off"]) expect(await s.post(route, { code: "123456" })).toEqual([409, { error: "not_on" }]);
    expect(await s.post("recover", { recovery })).toEqual([409, { error: "not_on" }]);
    expect((await s.call("GET", "/account"))[1].twoStep).toBe(false);
  });

  it("limits the two-step routes apart from the other changes, and takes only POST", async () => {
    const s = await setup();
    await s.enrol();
    expect(await s.call("GET", "/account/2fa/check")).toEqual([404, { error: "not_found" }]);
    expect(await s.post("nothing", {})).toEqual([404, { error: "not_found" }]);
    for (let i = 0; i < 40; i++) await s.post("recover", { recovery: "x" });
    expect(await s.post("check", { code: "1" })).toEqual([429, { error: "too_many_requests" }]);
    expect((await s.post("check", { code: "1" }, { ip: "198.51.100.7" }))[0]).toBe(403);
  });
});

describe("recovery", () => {
  it("keeps the old secret until confirm, then drops old proofs and gives a new code", async () => {
    const s = await setup();
    const { secret, proof, recovery } = await s.enrol();
    expect(await s.post("recover", { recovery: "AAAA-AAAA-AAAA-AAAA" })).toEqual([403, { error: "wrong_code" }]);
    const [status, made] = await s.post("recover", { recovery: ` ${recovery.toLowerCase().replaceAll("-", " ")} ` });
    expect(status).toBe(200);
    expect(made.secret).not.toBe(secret);
    expect(await s.post("key", { mail: s.sent[0].code })).toEqual([409, { error: "expired" }]);
    expect((await s.post("check", { code: s.code(secret) }))[0]).toBe(200);
    expect((await s.call("GET", "/account", { proof }))[0]).toBe(200);
    expect((await s.post("recover", { recovery }))[0]).toBe(200);
    const latest = (s.store().get("twoStepNew") as { secret: string }).secret;
    const [, done] = await s.post("confirm", { code: s.code(latest), secret: latest });
    expect(done.recovery).not.toBe(recovery);
    expect((await s.call("GET", "/account", { proof }))[0]).toBe(403);
    expect((await s.call("GET", "/account", { proof: done.proof }))[0]).toBe(200);
    expect(await s.post("recover", { recovery })).toEqual([403, { error: "wrong_code" }]);
  });

  it("cannot be broken by a thief who guesses without the new secret", async () => {
    const s = await setup();
    const { secret, recovery } = await s.enrol();
    for (let i = 0; i < 10; i++) await s.post("check", { code: wrongFor(secret, s.deps.clock.t) }, { ip: `198.51.100.${i}` });
    const [, made] = await s.post("recover", { recovery });
    for (let i = 0; i < 8; i++) {
      expect(await s.post("confirm", { code: "000000", secret: secret }, { ip: "198.51.100.9" })).toEqual([409, { error: "expired" }]);
    }
    expect((await s.post("confirm", { code: s.code(made.secret), secret: made.secret }))[0]).toBe(200);
  });

  it("forgets wrong tries after a right code", async () => {
    const s = await setup();
    const { secret } = await s.enrol();
    await s.post("check", { code: wrongFor(secret, s.deps.clock.t) });
    expect(s.store().get("twoStep").wrong).toHaveLength(1);
    expect((await s.post("check", { code: s.code(secret) }))[0]).toBe(200);
    expect(s.store().get("twoStep").wrong).toEqual([]);
  });

  it("limits tries per visitor to 10 in 10 minutes", async () => {
    const s = await setup();
    await s.enrol();
    for (let i = 0; i < 10; i++) expect((await s.post("recover", { recovery: "x" }))[0]).toBe(403);
    expect(await s.post("recover", { recovery: "x" })).toEqual([429, { error: "too_many_requests" }]);
    expect((await s.post("recover", { recovery: "x" }, { ip: "198.51.100.7" }))[0]).toBe(403);
  });
});

describe("closing and the owner", () => {
  it("deletes everything when the customer closes the account", async () => {
    const s = await setup();
    const { proof, recovery } = await s.enrol();
    await s.post("recover", { recovery });
    expect(await s.call("DELETE", "/account", { proof })).toEqual([200, { deleted: true }]);
    expect([...s.store().keys()]).toEqual([]);
  });

  it("deletes everything when the owner deletes the customer", async () => {
    const s = await setup();
    const { recovery } = await s.enrol();
    await s.post("recover", { recovery });
    expect(await changeCustomer(s.env, s.deps.clock.t, "uid-1", { type: "delete" })).toEqual({ ok: true });
    expect([...s.store().keys()]).toEqual([]);
  });

  it("turns two-step off for the address stored at enrolment only", async () => {
    const s = await setup();
    const { recovery } = await s.enrol();
    await s.post("recover", { recovery });
    const admin = new AdminApi({} as ExecutionContext, s.env);
    expect(await admin.twoStepOff("uid-1", "b@example.com")).toEqual({ ok: false, status: 409, error: "email_changed", email: EMAIL });
    expect(await admin.twoStepOff("sub_1", EMAIL)).toEqual({ ok: false, status: 400, error: "bad_request" });
    expect(await admin.twoStepOff("uid-1", "A@Example.com")).toEqual({ ok: true });
    expect([s.store().has("twoStep"), s.store().has("twoStepNew"), s.store().has("account")]).toEqual([false, false, true]);
    expect(await admin.twoStepOff("uid-1", EMAIL)).toEqual({ ok: false, status: 409, error: "not_on" });
  });
});

describe("console output", () => {
  it("never carries a secret, a code or a proof", async () => {
    const lines: string[] = [];
    for (const name of ["log", "error", "warn", "info", "debug"] as const) vi.spyOn(console, name).mockImplementation((...args) => void lines.push(args.join(" ")));
    const s = await setup();
    const { secret, proof, recovery } = await s.enrol();
    const code = s.code(secret);
    await s.post("check", { code });
    await s.post("check", { code });
    await s.post("recover", { recovery });
    const other = await setup();
    await other.trial();
    other.env.MAIL.send = async (_email: string, sent: string) => {
      throw new Error(sent);
    };
    await other.post("start", {});
    const printed = lines.join("\n");
    for (const value of [secret, proof, recovery, code, ...s.sent.map((m) => m.code)]) expect(printed).not.toContain(value);
    expect(printed).toBe("");
  });
});
