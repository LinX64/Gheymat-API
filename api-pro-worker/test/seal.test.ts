import { describe, expect, it } from "vitest";
import { decodeBase64 } from "../src/b64";
import { EnvelopeError, openEnvelope, opaquePath } from "../src/seal";
import { feedKeys, ISSUED, seal, vectors } from "./helpers";

const pub = Object.fromEntries(Object.entries(vectors.signingPublicKeys).map(([k, v]) => [k, decodeBase64(v)]));
const open = (env: unknown, logical: string, options = {}) =>
  openEnvelope(env, feedKeys.encKey, pub, logical, { now: ISSUED * 1000, ...options });

describe("python vectors", () => {
  for (const v of vectors.vectors) {
    it(`vector ${v.name}`, () => {
      const run = () => open(JSON.parse(v.envelope), v.logical);
      if (v.plaintext === null) expect(run).toThrow(EnvelopeError);
      else expect(run().doc).toEqual(JSON.parse(v.plaintext));
    });
  }

  it("derives the published opaque paths", () => {
    const fx = vectors as unknown as { opaquePaths: Record<string, string> };
    for (const [logical, path] of Object.entries(fx.opaquePaths)) expect(opaquePath(feedKeys.pathKey, logical)).toBe(path);
  });
});

describe("envelope checks", () => {
  const good = seal("v1/latest", { a: 1 });

  it("opens a valid envelope", () => expect(open(good, "v1/latest")).toEqual({ doc: { a: 1 }, issued: ISSUED }));
  it("rejects a different logical path", () => expect(() => open(good, "v1/other")).toThrow("bad signature"));
  it("rejects a bad signature", () => {
    const sig = decodeBase64(good.sig);
    sig[0] ^= 1;
    expect(() => open({ ...good, sig: Buffer.from(sig).toString("base64") }, "v1/latest")).toThrow("bad signature");
  });
  it("rejects an unknown kid", () => expect(() => open(seal("v1/latest", {}, ISSUED, 1) && { ...good, kid: 9 }, "v1/latest")).toThrow("unknown signing key"));
  it("rejects a future issued", () => {
    const future = seal("v1/latest", {}, ISSUED + 301);
    expect(() => open(future, "v1/latest")).toThrow("future");
    expect(open(seal("v1/latest", {}, ISSUED + 299), "v1/latest").issued).toBe(ISSUED + 299);
  });
  it("rejects rollback but accepts equal", () => {
    expect(() => open(good, "v1/latest", { lastAccepted: ISSUED + 1 })).toThrow("older");
    expect(open(good, "v1/latest", { lastAccepted: ISSUED }).issued).toBe(ISSUED);
  });
  it("rejects bad base64", () => {
    const urlSafe = good.sig.replace(/\+/g, "-").replace(/\//g, "_");
    const cases = [good.sig.replace(/=+$/, ""), good.sig + "A", good.sig.slice(0, 10) + "!" + good.sig.slice(11), " " + good.sig];
    if (urlSafe !== good.sig) cases.push(urlSafe);
    for (const bad of cases) expect(() => open({ ...good, sig: bad }, "v1/latest")).toThrow(EnvelopeError);
    expect(() => open({ ...good, nonce: good.nonce.slice(0, 15) + "-" }, "v1/latest")).toThrow(EnvelopeError);
  });
  it("rejects wrong versions and lengths", () => {
    expect(() => open({ ...good, v: 1 }, "v1/latest")).toThrow("version");
    expect(() => open({ ...good, nonce: "AAAA" }, "v1/latest")).toThrow("length");
    expect(() => open({ ...good, sig: "AAAA" }, "v1/latest")).toThrow("length");
    expect(() => open({ ...good, ciphertext: "AAAA" }, "v1/latest")).toThrow("length");
    expect(() => open([], "v1/latest")).toThrow(EnvelopeError);
    expect(() => open({ ...good, issued: "1" }, "v1/latest")).toThrow(EnvelopeError);
  });
});
