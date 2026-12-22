import { execFileSync, spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

const script = join(__dirname, "..", "scripts", "check-config.mjs");
const run = (file: string) => spawnSync("node", [script, file], { encoding: "utf8" });

describe("check-config", () => {
  it("fails on a placeholder and passes on a filled config", () => {
    const dir = mkdtempSync(join(tmpdir(), "cfg-"));
    const bad = join(dir, "bad.toml");
    const good = join(dir, "good.toml");
    writeFileSync(bad, 'id = "REPLACE_WITH_KV_NAMESPACE_ID"\n');
    writeFileSync(good, 'id = "abc"\n');
    expect(run(bad).status).toBe(1);
    expect(run(good).status).toBe(0);
  });
  it("is wired into deploy and the committed config has no Stripe base override", () => {
    const pkg = JSON.parse(readFileSync(join(__dirname, "..", "package.json"), "utf8")) as { scripts: Record<string, string> };
    expect(pkg.scripts["check-config"]).toBeDefined();
    expect(pkg.scripts.deploy.startsWith("npm run check-config")).toBe(true);
    for (const file of ["wrangler.toml", "src/env.ts", "src/stripe.ts", "README.md"]) {
      expect(readFileSync(join(__dirname, "..", file), "utf8")).not.toContain("STRIPE_API_BASE");
    }
  });
});

describe("fill-config", () => {
  const fill = join(__dirname, "..", "scripts", "fill-config.mjs");
  const kv = "0123456789abcdef0123456789abcdef";
  const keys = `{"1":"${"A/+".repeat(14)}A=","2":"${"b".repeat(43)}="}`;
  const attempt = (env: Record<string, string>) => {
    const file = join(mkdtempSync(join(tmpdir(), "fill-")), "wrangler.toml");
    writeFileSync(file, readFileSync(join(__dirname, "..", "wrangler.toml"), "utf8"));
    const { status } = spawnSync("node", [fill, file], { encoding: "utf8", env: { PATH: process.env.PATH ?? "", ...env } });
    return { status, file, text: readFileSync(file, "utf8") };
  };
  it("fills the committed config so that check-config passes", () => {
    const { status, file, text } = attempt({ KV_NAMESPACE_ID: kv, SIGNING_PUBLIC_KEYS: keys });
    expect(status).toBe(0);
    expect(text).toContain(`id = "${kv}"`);
    expect(text).toContain(`SIGNING_PUBLIC_KEYS = '${keys}'`);
    expect(run(file).status).toBe(0);
  });
  it("refuses missing or malformed values", () => {
    expect(attempt({}).status).toBe(1);
    expect(attempt({ KV_NAMESPACE_ID: kv }).status).toBe(1);
    expect(attempt({ KV_NAMESPACE_ID: kv, SIGNING_PUBLIC_KEYS: '{"1":"x"}' }).status).toBe(1);
    expect(attempt({ KV_NAMESPACE_ID: "", SIGNING_PUBLIC_KEYS: keys }).status).toBe(1);
  });
});

describe("reissue", () => {
  it("prints the steps that revoke the previous key of the subscription", () => {
    const out = execFileSync("node", [join(__dirname, "..", "scripts", "reissue.mjs"), "pro", "cus_1", "sub_1"], { encoding: "utf8" });
    expect(out).toContain('sub:sub_1');
    expect(out).toContain("revoked");
    expect(out.indexOf("OLD=")).toBeLessThan(out.indexOf('"sub:sub_1" "'));
  });
});
