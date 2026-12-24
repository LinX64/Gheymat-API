import { createServer } from "node:http";
import { writeFileSync } from "node:fs";
import { chacha20poly1305 } from "@noble/ciphers/chacha.js";
import { ed25519 } from "@noble/curves/ed25519.js";
import { hkdf } from "@noble/hashes/hkdf.js";
import { hmac } from "@noble/hashes/hmac.js";
import { sha256 } from "@noble/hashes/sha2.js";
import { bytesToHex } from "@noble/hashes/utils.js";

const port = Number(process.env.FEED_PORT || 8792);
const outFile = process.argv[2];
const text = new TextEncoder();
const master = Uint8Array.from({ length: 32 }, (_, i) => 100 + i);
const seed = Uint8Array.from({ length: 32 }, (_, i) => 200 + i);
const b64 = (bytes) => Buffer.from(bytes).toString("base64");
const pathKey = hkdf(sha256, master, undefined, text.encode("gheymat/v2/path"), 32);
const encKey = hkdf(sha256, master, undefined, text.encode("gheymat/v2/enc"), 32);
const magic = text.encode("gheymat-seal");

function header(logical, issued, nonce, kid) {
  const path = text.encode(logical);
  const out = new Uint8Array(magic.length + 4 + path.length + 8 + nonce.length);
  const view = new DataView(out.buffer);
  let o = 0;
  out.set(magic, o);
  o += magic.length;
  out[o++] = 2;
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

function seal(logical, doc, issued) {
  const nonce = crypto.getRandomValues(new Uint8Array(12));
  const aad = header(logical, issued, nonce, 1);
  const ciphertext = chacha20poly1305(encKey, nonce, aad).encrypt(text.encode(JSON.stringify(doc)));
  const signed = new Uint8Array(aad.length + ciphertext.length);
  signed.set(aad);
  signed.set(ciphertext, aad.length);
  return { v: 2, kid: 1, issued, nonce: b64(nonce), ciphertext: b64(ciphertext), sig: b64(ed25519.sign(signed, seed)) };
}

const issued = Math.floor(Date.now() / 1000) - 30;
const today = new Date();
const points = Array.from({ length: 10 }, (_, i) => {
  const d = new Date(today.getTime() - (9 - i) * 86400000).toISOString().slice(0, 10);
  return { date: d, price: 100 + i, buy: 99 + i, sell: 101 + i, source: "internal-only" };
});

const docs = {
  "v1/latest": {
    seq: 1,
    source: "internal-only",
    rates: [
      { code: "usd", kind: "currency", unit: 1, quote: "toman", buy: 100, sell: 101, price: null, en: "US Dollar", fa: "دلار", flag: "us", source: "internal-only", fetchedAt: "x", computed: false },
      { code: "btc", kind: "crypto", unit: 1, quote: "usd", buy: null, sell: null, price: 90000, usdPrice: 90000, tomanPrice: 9000000, en: "Bitcoin", fa: "بیت", flag: "", computed: true },
    ],
  },
  "v1/history/usd": { code: "usd", days: 10, source: "internal-only", points },
  "v1/ai/forecast/usd": {
    code: "usd",
    generatedAt: new Date().toISOString(),
    basis: { date: points[9].date, price: 109 },
    horizonDays: 7,
    target: points[9].date,
    likely: 110,
    low: 105,
    high: 115,
    coverage: 0.8,
    signals: { internal: 1 },
    method: "internal-only",
    headline: "internal-only",
  },
};

const byPath = new Map();
for (const [logical, doc] of Object.entries(docs)) {
  const opaque = `/d/${bytesToHex(hmac(sha256, pathKey, text.encode(logical))).slice(0, 32)}`;
  byPath.set(opaque, JSON.stringify(seal(logical, doc, issued)));
}

if (outFile) {
  writeFileSync(
    outFile,
    JSON.stringify({ payloadKey: b64(master), signingPublicKeys: { 1: b64(ed25519.getPublicKey(seed)) } }),
  );
}

createServer((req, res) => {
  const body = byPath.get(new URL(req.url, "http://x").pathname);
  if (!body) {
    res.writeHead(404);
    return res.end("nope");
  }
  res.writeHead(200, { "content-type": "application/json" });
  res.end(body);
}).listen(port, "127.0.0.1", () => console.log(`feed ${port}`));
