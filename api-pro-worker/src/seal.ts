import { chacha20poly1305 } from "@noble/ciphers/chacha.js";
import { ed25519 } from "@noble/curves/ed25519.js";
import { hkdf } from "@noble/hashes/hkdf.js";
import { hmac } from "@noble/hashes/hmac.js";
import { sha256 } from "@noble/hashes/sha2.js";
import { bytesToHex } from "@noble/hashes/utils.js";
import { decodeBase64 } from "./b64";

export const VERSION = 2;
export const MAX_ENVELOPE_BYTES = 2 * 1024 * 1024;
export const MAX_FUTURE_SECONDS = 5 * 60;
const MAGIC = new TextEncoder().encode("gheymat-seal");
const NONCE_LEN = 12;
const TAG_LEN = 16;
const SIG_LEN = 64;
const KEY_LEN = 32;
const OPAQUE_LEN = 32;
const text = new TextEncoder();

export class EnvelopeError extends Error {}

export interface FeedKeys {
  pathKey: Uint8Array;
  encKey: Uint8Array;
}

export function deriveKeys(master: Uint8Array): FeedKeys {
  if (master.length !== KEY_LEN) throw new EnvelopeError("payload key must be 32 bytes");
  return {
    pathKey: hkdf(sha256, master, undefined, text.encode("gheymat/v2/path"), KEY_LEN),
    encKey: hkdf(sha256, master, undefined, text.encode("gheymat/v2/enc"), KEY_LEN),
  };
}

export function opaquePath(pathKey: Uint8Array, logical: string): string {
  return "d/" + bytesToHex(hmac(sha256, pathKey, text.encode(logical))).slice(0, OPAQUE_LEN);
}

export function buildHeader(logical: string, issued: number, nonce: Uint8Array, kid: number): Uint8Array {
  const path = text.encode(logical);
  const out = new Uint8Array(MAGIC.length + 2 + 2 + path.length + 8 + nonce.length);
  const view = new DataView(out.buffer);
  let o = 0;
  out.set(MAGIC, o);
  o += MAGIC.length;
  out[o++] = VERSION;
  out[o++] = kid;
  view.setUint16(o, path.length);
  o += 2;
  out.set(path, o);
  o += path.length;
  view.setBigUint64(o, BigInt(issued));
  o += 8;
  out.set(nonce, o);
  return out;
}

function intField(envelope: Record<string, unknown>, name: string): number {
  const value = envelope[name];
  if (typeof value !== "number" || !Number.isInteger(value)) throw new EnvelopeError(`${name} is not an integer`);
  return value;
}

function bytesField(envelope: Record<string, unknown>, name: string): Uint8Array {
  const value = envelope[name];
  if (typeof value !== "string") throw new EnvelopeError(`${name} is not a string`);
  try {
    return decodeBase64(value);
  } catch {
    throw new EnvelopeError("bad base64");
  }
}

export interface OpenOptions {
  now: number;
  lastAccepted?: number | null;
}

export function openEnvelope(
  envelope: unknown,
  encKey: Uint8Array,
  publicKeys: Readonly<Record<string, Uint8Array>>,
  logical: string,
  options: OpenOptions,
): { doc: unknown; issued: number } {
  if (typeof envelope !== "object" || envelope === null || Array.isArray(envelope)) {
    throw new EnvelopeError("envelope is not an object");
  }
  const env = envelope as Record<string, unknown>;
  if (intField(env, "v") !== VERSION) throw new EnvelopeError("unsupported envelope version");
  const kid = intField(env, "kid");
  const publicKey = Object.hasOwn(publicKeys, String(kid)) ? publicKeys[String(kid)] : undefined;
  if (kid < 0 || kid > 0xff || !publicKey) throw new EnvelopeError("unknown signing key");
  const issued = intField(env, "issued");
  if (issued < 0 || !Number.isSafeInteger(issued)) throw new EnvelopeError("issued out of range");
  const nonce = bytesField(env, "nonce");
  const ciphertext = bytesField(env, "ciphertext");
  const signature = bytesField(env, "sig");
  if (nonce.length !== NONCE_LEN || signature.length !== SIG_LEN || ciphertext.length < TAG_LEN) {
    throw new EnvelopeError("bad field length");
  }
  const aad = buildHeader(logical, issued, nonce, kid);
  const signed = new Uint8Array(aad.length + ciphertext.length);
  signed.set(aad);
  signed.set(ciphertext, aad.length);
  let valid = false;
  try {
    valid = ed25519.verify(signature, signed, publicKey);
  } catch {
    valid = false;
  }
  if (!valid) throw new EnvelopeError("bad signature");
  if (issued - options.now / 1000 > MAX_FUTURE_SECONDS) throw new EnvelopeError("envelope is dated in the future");
  if (options.lastAccepted != null && issued < options.lastAccepted) {
    throw new EnvelopeError("envelope older than the last accepted one");
  }
  let plaintext: Uint8Array;
  try {
    plaintext = chacha20poly1305(encKey, nonce, aad).decrypt(ciphertext);
  } catch {
    throw new EnvelopeError("cannot open envelope");
  }
  try {
    return { doc: JSON.parse(new TextDecoder("utf-8", { fatal: true, ignoreBOM: false }).decode(plaintext)), issued };
  } catch {
    throw new EnvelopeError("plaintext is not JSON");
  }
}
