import { describe, expect, it } from "vitest";
import { GoogleKeys, KeyUnavailable, verifyIdToken } from "../src/firebase";
import { canonicalIps, formatEntry, listAllows, parseAddress, parseEntry } from "../src/ip";
import { applyDaily, peekDaily, usageOf, type DailyState } from "../src/daily";
import { NOW } from "./helpers";

const PROJECT = "gheymat-6508d";
const b64 = (value: string | Uint8Array) => Buffer.from(value).toString("base64url");

async function signer() {
  const pair = (await crypto.subtle.generateKey(
    { name: "RSASSA-PKCS1-v1_5", modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: "SHA-256" },
    true,
    ["sign", "verify"],
  )) as CryptoKeyPair;
  const jwk: JsonWebKey & { kid: string } = { ...(await crypto.subtle.exportKey("jwk", pair.publicKey) as JsonWebKey), kid: "k1", alg: "RS256", use: "sig" };
  return { privateKey: pair.privateKey, jwk };
}

async function mint(privateKey: CryptoKey, claims: Record<string, unknown>, header: Record<string, unknown> = { alg: "RS256", kid: "k1" }) {
  const head = b64(JSON.stringify(header));
  const body = b64(JSON.stringify(claims));
  const sig = await crypto.subtle.sign("RSASSA-PKCS1-v1_5", privateKey, new TextEncoder().encode(`${head}.${body}`));
  return `${head}.${body}.${b64(new Uint8Array(sig))}`;
}

function claims(over: Record<string, unknown> = {}): Record<string, unknown> {
  const iat = Math.floor(NOW / 1000) - 10;
  return { aud: PROJECT, iss: `https://securetoken.google.com/${PROJECT}`, sub: "uid-1", email: "a@example.com", email_verified: true, iat, auth_time: iat, exp: iat + 3600, ...over };
}

function keysFor(jwk: JsonWebKey, counter = { n: 0 }): GoogleKeys {
  return new GoogleKeys(async () => {
    counter.n++;
    return new Response(JSON.stringify({ keys: [jwk] }), { headers: { "cache-control": "max-age=3600" } });
  });
}

const day = (offset: number) => new Date(Date.UTC(2026, 0, 1) + offset * 86_400_000).toISOString().slice(0, 10);

describe("Firebase ID token check", () => {
  it("accepts a token signed by a published key and reports the email state", async () => {
    const s = await signer();
    const keys = keysFor(s.jwk);
    expect(await verifyIdToken(await mint(s.privateKey, claims()), PROJECT, keys, NOW)).toEqual({
      uid: "uid-1",
      email: "a@example.com",
      emailVerified: true,
      authTime: Math.floor(NOW / 1000) - 10,
    });
    expect(await verifyIdToken(await mint(s.privateKey, claims({ email_verified: false })), PROJECT, keys, NOW)).toMatchObject({
      emailVerified: false,
    });
  });

  it("refuses wrong audience, issuer, expiry, issue time, subject, email, algorithm and signature", async () => {
    const s = await signer();
    const other = await signer();
    const keys = keysFor(s.jwk);
    const nowS = Math.floor(NOW / 1000);
    const bad = [
      claims({ aud: "other" }),
      claims({ iss: "https://example.com" }),
      claims({ exp: nowS - 1 }),
      claims({ iat: nowS + 600 }),
      claims({ sub: "" }),
      claims({ email: undefined }),
    ];
    for (const c of bad) expect(await verifyIdToken(await mint(s.privateKey, c), PROJECT, keys, NOW)).toBeNull();
    expect(await verifyIdToken(await mint(s.privateKey, claims(), { alg: "HS256", kid: "k1" }), PROJECT, keys, NOW)).toBeNull();
    expect(await verifyIdToken(await mint(other.privateKey, claims()), PROJECT, keys, NOW)).toBeNull();
    expect(await verifyIdToken("a.b", PROJECT, keys, NOW)).toBeNull();
    expect(await verifyIdToken(`${"a".repeat(9000)}.b.c`, PROJECT, keys, NOW)).toBeNull();
    expect(await verifyIdToken("a.b.c", PROJECT, keys, NOW)).toBeNull();
  });

  it("downloads keys again only after the cooldown when callers send unknown key ids", async () => {
    const s = await signer();
    const counter = { n: 0 };
    const keys = keysFor(s.jwk, counter);
    const unknown = await mint(s.privateKey, claims(), { alg: "RS256", kid: "nope" });
    expect(await verifyIdToken(unknown, PROJECT, keys, NOW)).toBeNull();
    expect(await verifyIdToken(unknown, PROJECT, keys, NOW + 1000)).toBeNull();
    expect(counter.n).toBe(1);
    expect(await verifyIdToken(unknown, PROJECT, keys, NOW + 120_000)).toBeNull();
    expect(counter.n).toBe(2);
  });

  it("refreshes published keys after their max-age", async () => {
    const s = await signer();
    const counter = { n: 0 };
    const keys = keysFor(s.jwk, counter);
    await verifyIdToken(await mint(s.privateKey, claims()), PROJECT, keys, NOW);
    const later = Math.floor((NOW + 3_601_000) / 1000);
    await verifyIdToken(await mint(s.privateKey, claims({ iat: later - 10, exp: later + 3600 })), PROJECT, keys, NOW + 3_601_000);
    expect(counter.n).toBe(2);
  });

  function switching(jwk: JsonWebKey) {
    const state = { n: 0, down: false };
    const keys = new GoogleKeys(async () => {
      state.n++;
      if (state.down) return new Response("no", { status: 500 });
      return new Response(JSON.stringify({ keys: [jwk] }), { headers: { "cache-control": "max-age=3600" } });
    });
    return { keys, state };
  }

  const tokenAt = (privateKey: CryptoKey, at: number, header?: Record<string, unknown>) =>
    mint(privateKey, claims({ iat: Math.floor(at / 1000) - 10, exp: Math.floor(at / 1000) + 3600 }), header);

  it("serves the last good keys while a refresh fails, asking once a minute, for at most a day", async () => {
    const s = await signer();
    const { keys, state } = switching(s.jwk);
    await verifyIdToken(await tokenAt(s.privateKey, NOW), PROJECT, keys, NOW);
    state.down = true;
    const stale = NOW + 3_601_000;
    const token = await tokenAt(s.privateKey, stale);
    expect(await verifyIdToken(token, PROJECT, keys, stale)).toMatchObject({ uid: "uid-1" });
    expect(await verifyIdToken(token, PROJECT, keys, stale + 1000)).toMatchObject({ uid: "uid-1" });
    expect(state.n).toBe(2);
    const unknown = await tokenAt(s.privateKey, stale, { alg: "RS256", kid: "nope" });
    await expect(verifyIdToken(unknown, PROJECT, keys, stale + 2000)).rejects.toBeInstanceOf(KeyUnavailable);
    const old = NOW + 86_400_000;
    await expect(verifyIdToken(await tokenAt(s.privateKey, old), PROJECT, keys, old)).rejects.toBeInstanceOf(KeyUnavailable);
    state.down = false;
    expect(await verifyIdToken(await tokenAt(s.privateKey, old + 1000), PROJECT, keys, old + 1000)).toMatchObject({ uid: "uid-1" });
  });

  it("shares one refresh between callers that arrive together", async () => {
    const s = await signer();
    const { keys, state } = switching(s.jwk);
    const token = await tokenAt(s.privateKey, NOW);
    const both = await Promise.all([verifyIdToken(token, PROJECT, keys, NOW), verifyIdToken(token, PROJECT, keys, NOW)]);
    expect(both.map((user) => user?.uid)).toEqual(["uid-1", "uid-1"]);
    expect(state.n).toBe(1);
  });

  it("gives up on a refresh that never settles and starts a new one", async () => {
    const s = await signer();
    const counter = { n: 0 };
    const keys = new GoogleKeys(
      async () => {
        counter.n++;
        if (counter.n === 1) return new Promise<Response>(() => undefined);
        return new Response(JSON.stringify({ keys: [s.jwk] }), { headers: { "cache-control": "max-age=3600" } });
      },
      undefined,
      20,
    );
    const token = await tokenAt(s.privateKey, NOW);
    await expect(verifyIdToken(token, PROJECT, keys, NOW)).rejects.toBeInstanceOf(KeyUnavailable);
    expect(await verifyIdToken(token, PROJECT, keys, NOW + 20)).toMatchObject({ uid: "uid-1" });
    expect(counter.n).toBe(2);
  });

  it("reports an unavailable key download instead of an invalid token", async () => {
    const s = await signer();
    const token = await mint(s.privateKey, claims());
    const failing = [
      new GoogleKeys(async () => new Response("no", { status: 500 })),
      new GoogleKeys(async () => {
        throw new Error("offline");
      }),
      new GoogleKeys(async () => new Response("{}")),
    ];
    for (const keys of failing) await expect(verifyIdToken(token, PROJECT, keys, NOW)).rejects.toBeInstanceOf(KeyUnavailable);
  });
});

describe("IP list", () => {
  it("parses IPv4, IPv6 and mapped addresses and rejects malformed input", () => {
    expect(parseAddress("203.0.113.4")).toEqual({ family: 4, bytes: [203, 0, 113, 4] });
    expect(parseAddress("::ffff:203.0.113.4")).toEqual({ family: 4, bytes: [203, 0, 113, 4] });
    expect(parseAddress("::ffff:cb00:7104")).toEqual({ family: 4, bytes: [203, 0, 113, 4] });
    expect(parseAddress("2001:db8::1")?.family).toBe(6);
    for (const bad of ["256.1.1.1", "1.2.3", "2001:db8::1::2", "gggg::1", "1:2:3", ""]) expect(parseAddress(bad)).toBeNull();
  });

  it("canonicalises entries and limits prefixes and list size", () => {
    expect(canonicalIps(["2001:0db8:0000:0000:0000:0000:0000:0001", "203.0.113.4", "203.0.113.4", "::ffff:198.51.100.7"])).toEqual([
      "2001:db8::1",
      "203.0.113.4",
      "198.51.100.7",
    ]);
    expect(canonicalIps(["203.0.113.9/24"])).toEqual(["203.0.113.9/24"]);
    expect(canonicalIps(["2001:db8::/64"])).toEqual(["2001:db8::/64"]);
    expect(canonicalIps(["1.2.3.4/32"])).toEqual(["1.2.3.4"]);
    expect(canonicalIps(["0.0.0.0/8"])).toBeNull();
    expect(canonicalIps(["2001:db8::/16"])).toBeNull();
    expect(canonicalIps(Array(11).fill("1.1.1.1"))).toBeNull();
    expect(canonicalIps("1.1.1.1")).toBeNull();
    expect(canonicalIps([3])).toBeNull();
    expect(canonicalIps(["1.2.3.4/24/1"])).toBeNull();
    expect(canonicalIps(["1.2.3.4/x"])).toBeNull();
    const entry = parseEntry("2001:db8::/64");
    expect(entry === null ? "" : formatEntry(entry)).toBe("2001:db8::/64");
  });

  it("matches single addresses and CIDR ranges and fails closed without an address", () => {
    expect(listAllows([], null)).toBe(true);
    expect(listAllows(["203.0.113.4"], "203.0.113.4")).toBe(true);
    expect(listAllows(["203.0.113.4"], "203.0.113.5")).toBe(false);
    expect(listAllows(["203.0.113.0/24"], "203.0.113.200")).toBe(true);
    expect(listAllows(["203.0.113.0/24"], "203.0.114.1")).toBe(false);
    expect(listAllows(["2001:db8::/64"], "2001:db8::5")).toBe(true);
    expect(listAllows(["2001:db8::/64"], "2001:db9::5")).toBe(false);
    expect(listAllows(["203.0.113.4"], "::ffff:203.0.113.4")).toBe(true);
    expect(listAllows(["203.0.113.4"], null)).toBe(false);
    expect(listAllows(["203.0.113.4"], "garbage")).toBe(false);
  });
});

describe("usage history", () => {
  it("archives a finished day when the next day starts and keeps total and since", () => {
    const first = applyDaily(undefined, "2026-12-24", 100).next;
    const second = applyDaily(first, "2026-12-24", 100).next;
    const next = applyDaily(second, "2026-12-26", 100).next;
    expect(next).toMatchObject({ day: "2026-12-26", count: 1, total: 3, since: "2026-12-24", days: [{ day: "2026-12-24", count: 2 }] });
  });

  it("reports zero-filled days since counting began without writing", () => {
    const state = applyDaily(undefined, "2026-12-20", 100).next;
    expect(usageOf(state, "2026-12-22")).toEqual({
      today: 0,
      total: 1,
      since: "2026-12-20",
      days: [
        { day: "2026-12-20", count: 1 },
        { day: "2026-12-21", count: 0 },
        { day: "2026-12-22", count: 0 },
      ],
    });
  });

  it("reads legacy counters as counted from their day", () => {
    expect(usageOf({ day: "2026-12-24", count: 4 }, "2026-12-24")).toEqual({
      today: 4,
      total: 4,
      since: "2026-12-24",
      days: [{ day: "2026-12-24", count: 4 }],
    });
  });

  it("keeps at most thirty days and reports a thirty day window", () => {
    let state: DailyState | undefined;
    for (let i = 0; i < 40; i++) state = applyDaily(state, day(i), 1000).next;
    const usage = usageOf(state, day(39));
    expect(usage.days).toHaveLength(30);
    expect(usage.days[0].day).toBe(day(10));
    expect(usage.total).toBe(40);
  });

  it("caps a lifetime allowance across days and refuses when it is used up", () => {
    let state = applyDaily(undefined, "2026-12-24", 5, true).next;
    for (let i = 0; i < 4; i++) state = applyDaily(state, "2026-12-24", 5, true).next;
    expect(applyDaily(state, "2026-12-25", 5, true).result).toEqual({ ok: false, remaining: 0, limit: 5 });
    expect(peekDaily(state, "2026-12-30", 5, true)).toEqual({ ok: false, remaining: 0, limit: 5 });
    expect(peekDaily(state, "2026-12-30", 5)).toEqual({ ok: true, remaining: 5, limit: 5 });
  });
});
