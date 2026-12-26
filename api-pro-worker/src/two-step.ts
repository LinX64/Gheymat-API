import { bytesToHex } from "@noble/hashes/utils.js";
import type { AccountRecord } from "./accounts";
import type { Deps, Env } from "./env";
import type { VerifiedUser } from "./firebase";
import { fail, json } from "./http";
import { ipBucket } from "./ip";
import { refuse, sha256Hex, type Outcome } from "./keys";
import { callLimiter } from "./limiter";
import { constantTimeEqual } from "./stripe";

const ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";
const STEP_MS = 30_000;
const PENDING_MS = 10 * 60 * 1000;
const PROOF_MS = 12 * 60 * 60 * 1000;
const MAX_PROOFS = 10;
const PENDING_TRIES = 5;
const VISITOR_WRONG = 5;
const VISITOR_WINDOW_MS = 15 * 60 * 1000;
const ACCOUNT_WRONG = 10;
const ACCOUNT_WINDOW_MS = 60 * 60 * 1000;
const MAIL_LIMIT = 3;
const MAIL_WINDOW_MS = 60 * 60 * 1000;
const RECOVER_LIMIT = 10;
const RECOVER_WINDOW_MS = 10 * 60 * 1000;
const PROOF_FORMAT = /^[0-9a-f]{64}$/;

interface Wrong {
  at: number;
  who: string;
}

interface TwoStep {
  secret: string;
  step: number;
  email: string;
  recovery: string;
  proofs: { hash: string; until: number }[];
  wrong: Wrong[];
}

interface Pending {
  secret: string;
  mail: string | null;
  tries: number;
  until: number;
}

export type TwoStepCall =
  | { op: "gate"; proof: string | null; now: number }
  | { op: "start"; mail: string; now: number }
  | { op: "key"; mail: string; email: string; now: number }
  | { op: "confirm"; code: unknown; secret: string; email: string; now: number }
  | { op: "check" | "off"; code: unknown; who: string; now: number }
  | { op: "recover"; recovery: string; email: string; now: number }
  | { op: "adminOff"; email: string };

export interface TwoStepResult {
  status: number;
  body: Record<string, unknown>;
}

const done = (body: Record<string, unknown>): TwoStepResult => ({ status: 200, body });
const no = (status: number, error: string, extra: Record<string, unknown> = {}): TwoStepResult => ({ status, body: { error, ...extra } });

function randomBytes(length: number): Uint8Array {
  return crypto.getRandomValues(new Uint8Array(length));
}

function base32(bytes: Uint8Array): string {
  const bits = [...bytes].map((byte) => byte.toString(2).padStart(8, "0")).join("");
  return (bits.match(/.{1,5}/g) ?? []).map((five) => ALPHABET[Number.parseInt(five.padEnd(5, "0"), 2)]).join("");
}

function unbase32(text: string): Uint8Array<ArrayBuffer> {
  const bits = [...text].map((letter) => ALPHABET.indexOf(letter).toString(2).padStart(5, "0")).join("");
  return Uint8Array.from(bits.match(/.{8}/g) ?? [], (byte) => Number.parseInt(byte, 2));
}

async function codeAt(key: CryptoKey, step: number): Promise<string> {
  const counter = new DataView(new ArrayBuffer(8));
  counter.setBigUint64(0, BigInt(step));
  const mac = new DataView(await crypto.subtle.sign("HMAC", key, counter.buffer));
  const value = mac.getUint32(mac.getUint8(19) & 15) & 0x7fffffff;
  return String(value % 1_000_000).padStart(6, "0");
}

async function matchingStep(secret: string, code: unknown, now: number): Promise<number | null> {
  if (typeof code !== "string" || !/^\d{6}$/.test(code)) return null;
  const key = await crypto.subtle.importKey("raw", unbase32(secret), { name: "HMAC", hash: "SHA-1" }, false, ["sign"]);
  const current = Math.floor(now / STEP_MS);
  let found: number | null = null;
  for (const step of [current - 1, current, current + 1]) if ((await codeAt(key, step)) === code) found = step;
  return found;
}

function handOut(secret: string, email: string): TwoStepResult {
  return done({ secret, uri: `otpauth://totp/Gheymat%20AI:${encodeURIComponent(email)}?secret=${secret}&issuer=Gheymat%20AI` });
}

async function newProof(now: number) {
  const proof = bytesToHex(randomBytes(32));
  return { proof, until: now + PROOF_MS, stored: { hash: await sha256Hex(proof), until: now + PROOF_MS } };
}

function lockedUntil(wrong: Wrong[], who: string, now: number): number | null {
  const until = (list: Wrong[], limit: number, windowMs: number) => {
    const recent = list.filter(({ at }) => at > now - windowMs);
    return recent.length < limit ? 0 : recent[recent.length - limit].at + windowMs;
  };
  const mine = wrong.filter((one) => one.who === who);
  return Math.max(until(mine, VISITOR_WRONG, VISITOR_WINDOW_MS), until(wrong, ACCOUNT_WRONG, ACCOUNT_WINDOW_MS)) || null;
}

async function prepare(storage: DurableObjectStorage, secret: string, mail: string | null, now: number): Promise<void> {
  const until = now + PENDING_MS;
  await storage.put("twoStepNew", { secret, mail, tries: 0, until } satisfies Pending);
  await storage.setAlarm(until);
}

async function spendTry(storage: DurableObjectStorage, pending: Pending): Promise<TwoStepResult> {
  if (pending.tries + 1 >= PENDING_TRIES) await storage.delete("twoStepNew");
  else await storage.put("twoStepNew", { ...pending, tries: pending.tries + 1 });
  return no(403, "wrong_code");
}

async function handOutKey(storage: DurableObjectStorage, call: Extract<TwoStepCall, { op: "key" }>): Promise<TwoStepResult> {
  const pending = await storage.get<Pending>("twoStepNew");
  if (!pending || pending.until <= call.now || pending.mail === null) return no(409, "expired");
  if (!constantTimeEqual(pending.mail, call.mail)) return spendTry(storage, pending);
  await storage.put("twoStepNew", { ...pending, mail: null, tries: 0 });
  return handOut(pending.secret, call.email);
}

async function confirm(storage: DurableObjectStorage, call: Extract<TwoStepCall, { op: "confirm" }>): Promise<TwoStepResult> {
  const pending = await storage.get<Pending>("twoStepNew");
  if (!pending || pending.until <= call.now || pending.mail !== null || !constantTimeEqual(pending.secret, call.secret)) return no(409, "expired");
  const step = await matchingStep(pending.secret, call.code, call.now);
  if (step === null) return spendTry(storage, pending);
  const old = await storage.get<TwoStep>("twoStep");
  const recovery = base32(randomBytes(10));
  const { proof, until, stored } = await newProof(call.now);
  await storage.put("twoStep", {
    secret: pending.secret,
    step,
    email: old?.email ?? call.email,
    recovery: await sha256Hex(recovery),
    proofs: [stored],
    wrong: [],
  } satisfies TwoStep);
  await storage.delete("twoStepNew");
  return done({ proof, until, recovery: recovery.match(/.{4}/g)?.join("-") });
}

async function remove(storage: DurableObjectStorage): Promise<TwoStepResult> {
  await storage.delete("twoStepNew");
  await storage.delete("twoStep");
  return done({ ok: true });
}

async function useCode(storage: DurableObjectStorage, state: TwoStep, call: Extract<TwoStepCall, { op: "check" | "off" }>): Promise<TwoStepResult> {
  const locked = lockedUntil(state.wrong, call.who, call.now);
  if (locked !== null) return no(429, "locked", { until: locked });
  const step = await matchingStep(state.secret, call.code, call.now);
  if (step === null) {
    const wrong = [...state.wrong.filter(({ at }) => at > call.now - ACCOUNT_WINDOW_MS), { at: call.now, who: call.who }];
    await storage.put("twoStep", { ...state, wrong });
    return no(403, "wrong_code");
  }
  if (step <= state.step) return no(409, "code_used");
  if (call.op === "off") return remove(storage);
  const { proof, until, stored } = await newProof(call.now);
  const proofs = [...state.proofs.filter((one) => one.until > call.now), stored].slice(-MAX_PROOFS);
  await storage.put("twoStep", { ...state, step, proofs, wrong: [] });
  return done({ proof, until });
}

export async function twoStepOperation(storage: DurableObjectStorage, call: TwoStepCall): Promise<TwoStepResult> {
  if (call.op === "key") return handOutKey(storage, call);
  if (call.op === "confirm") return confirm(storage, call);
  const state = await storage.get<TwoStep>("twoStep");
  if (call.op === "gate") {
    const pass = !state || state.proofs.some((one) => one.until > call.now && one.hash === call.proof);
    return done({ on: Boolean(state), pass });
  }
  if (call.op === "start") {
    if (state) return no(409, "already_on");
    if (!(await storage.get<AccountRecord>("account"))?.keyHash) return no(409, "no_key");
    await prepare(storage, base32(randomBytes(20)), call.mail, call.now);
    return done({ ok: true });
  }
  if (!state) return no(409, "not_on");
  if ("who" in call) return useCode(storage, state, call);
  if (call.op === "adminOff") {
    return state.email.toLowerCase() === call.email.trim().toLowerCase() ? remove(storage) : no(409, "email_changed", { email: state.email });
  }
  if (!constantTimeEqual(state.recovery, call.recovery)) return no(403, "wrong_code");
  const secret = base32(randomBytes(20));
  await prepare(storage, secret, null, call.now);
  return handOut(secret, call.email);
}

export async function callTwoStep(ns: DurableObjectNamespace, uid: string, call: TwoStepCall): Promise<TwoStepResult> {
  const stub = ns.get(ns.idFromName(`acct:${uid}`));
  const res = await stub.fetch("https://claim.internal/two-step", { method: "POST", body: JSON.stringify(call) });
  if (!res.ok) throw new Error("two-step unavailable");
  return (await res.json()) as TwoStepResult;
}

export async function twoStepGate(
  request: Request,
  env: Env,
  deps: Deps,
  uid: string,
  cors: Record<string, string>,
): Promise<{ on: boolean } | Response> {
  const presented = request.headers.get("x-gheymat-proof");
  const proof = presented !== null && PROOF_FORMAT.test(presented) ? await sha256Hex(presented) : null;
  const found = await callTwoStep(env.CLAIM, uid, { op: "gate", proof, now: deps.now() }).catch(() => null);
  if (found === null) return fail(503, "data_unavailable", cors);
  return found.body.pass ? { on: found.body.on === true } : fail(403, "code_needed", cors);
}

export async function turnTwoStepOff(env: Env, uid: string, email: string): Promise<Outcome<object>> {
  const { status, body } = await callTwoStep(env.CLAIM, uid, { op: "adminOff", email });
  return status === 200 ? { ok: true } : { ...body, ...refuse(status, body.error as string) };
}

export interface TwoStepRequest {
  env: Env;
  deps: Deps;
  user: VerifiedUser;
  ip: string | null;
  cors: Record<string, string>;
  action: string;
  body: Record<string, unknown>;
  hasKey: () => Promise<boolean>;
}

async function start({ env, deps, user, cors, hasKey }: TwoStepRequest): Promise<Response> {
  if (env.TWO_STEP !== "on") return fail(404, "not_found", cors);
  if (!(await hasKey())) return fail(409, "no_key", cors);
  const found = await callTwoStep(env.CLAIM, user.uid, { op: "gate", proof: null, now: deps.now() });
  if (found.body.on) return fail(409, "already_on", cors);
  const hit = await callLimiter(env.LIMITER, `2fa-mail:${user.uid}`, "hit", MAIL_LIMIT, MAIL_WINDOW_MS);
  if (!hit.ok) return fail(429, "too_many_requests", cors);
  const code = String(new DataView(randomBytes(4).buffer).getUint32(0) % 1_000_000).padStart(6, "0");
  const sent = await env.MAIL.send(user.email, code).catch(() => ({ ok: false }));
  if (!sent.ok) return fail(503, "data_unavailable", cors);
  const started = await callTwoStep(env.CLAIM, user.uid, { op: "start", mail: await sha256Hex(code), now: deps.now() });
  return json(started.status, started.body, cors);
}

export async function handleTwoStep(request: TwoStepRequest): Promise<Response> {
  const { env, deps, user, ip, cors, action, body } = request;
  if (action === "start") return start(request);
  const now = deps.now();
  const who = ipBucket(ip ?? "unknown");
  let call: TwoStepCall;
  if (action === "key") call = { op: "key", mail: await sha256Hex(String(body.mail)), email: user.email, now };
  else if (action === "confirm") call = { op: "confirm", code: body.code, secret: String(body.secret), email: user.email, now };
  else if (action === "check" || action === "off") call = { op: action, code: body.code, who, now };
  else if (action === "recover") {
    const hit = await callLimiter(env.LIMITER, `2fa-recover:${who}`, "hit", RECOVER_LIMIT, RECOVER_WINDOW_MS);
    if (!hit.ok) return fail(429, "too_many_requests", cors);
    const typed = String(body.recovery).replace(/[\s-]/g, "").toUpperCase();
    call = { op: "recover", recovery: await sha256Hex(typed), email: user.email, now };
  } else return fail(404, "not_found", cors);
  const result = await callTwoStep(env.CLAIM, user.uid, call);
  return json(result.status, result.body, cors);
}
