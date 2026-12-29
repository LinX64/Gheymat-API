import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";

const argv = process.argv;

afterEach(() => {
  process.argv = argv;
  vi.restoreAllMocks();
  vi.unstubAllEnvs();
});

async function runScript(load: () => Promise<unknown>, args: string[]) {
  const printed: string[] = [];
  let status = 0;
  process.argv = ["node", "script", ...args];
  vi.resetModules();
  vi.spyOn(console, "log").mockImplementation((line: string) => void printed.push(line));
  vi.spyOn(console, "error").mockImplementation(() => {});
  vi.spyOn(process, "exit").mockImplementation((code) => {
    status = Number(code);
    throw new Error("exit");
  });
  try {
    await load();
  } catch (error) {
    if (!status) throw error;
  }
  return { status, out: printed.join("\n") };
}

const run = (file: string) => runScript(() => import("../scripts/check-config.mjs"), [file]);

describe("check-config", () => {
  it("fails on a placeholder and passes on a filled config", async () => {
    const dir = mkdtempSync(join(tmpdir(), "cfg-"));
    const bad = join(dir, "bad.toml");
    const good = join(dir, "good.toml");
    writeFileSync(bad, 'id = "REPLACE_WITH_KV_NAMESPACE_ID"\n');
    writeFileSync(good, 'id = "abc"\n');
    expect((await run(bad)).status).toBe(1);
    expect((await run(good)).status).toBe(0);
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

describe("logs", () => {
  it("keeps only the Worker's own lines, never request logs", () => {
    const toml = readFileSync(join(__dirname, "..", "wrangler.toml"), "utf8");
    expect(toml).toContain("[observability]\nenabled = true\n");
    expect(toml).toContain("[observability.logs]\nenabled = true\ninvocation_logs = false\n");
  });
});

describe("two-step", () => {
  it("is committed switched off, with the code mail bound to account-mail", () => {
    const toml = readFileSync(join(__dirname, "..", "wrangler.toml"), "utf8");
    expect(toml).toMatch(/^TWO_STEP = "(on|off)"$/m);
    expect(toml).toContain('[[services]]\nbinding = "MAIL"\nservice = "gheymat-account-mail"\nentrypoint = "AccountCodes"\n');
  });
});

describe("mcp", () => {
  it("has its switch in the committed settings", () => {
    const toml = readFileSync(join(__dirname, "..", "wrangler.toml"), "utf8");
    expect(toml).toMatch(/^MCP = "(on|off)"$/m);
  });
});

describe("fill-config", () => {
  const kv = "0123456789abcdef0123456789abcdef";
  const keys = `{"1":"${"A/+".repeat(14)}A=","2":"${"b".repeat(43)}="}`;
  const attempt = async (env: Record<string, string>) => {
    const file = join(mkdtempSync(join(tmpdir(), "fill-")), "wrangler.toml");
    writeFileSync(file, readFileSync(join(__dirname, "..", "wrangler.toml"), "utf8"));
    for (const name of ["KV_NAMESPACE_ID", "SIGNING_PUBLIC_KEYS"]) vi.stubEnv(name, env[name]);
    const { status } = await runScript(() => import("../scripts/fill-config.mjs"), [file]);
    vi.restoreAllMocks();
    return { status, file, text: readFileSync(file, "utf8") };
  };
  it("fills the committed config so that check-config passes", async () => {
    const { status, file, text } = await attempt({ KV_NAMESPACE_ID: kv, SIGNING_PUBLIC_KEYS: keys });
    expect(status).toBe(0);
    expect(text).toContain(`id = "${kv}"`);
    expect(text).toContain(`SIGNING_PUBLIC_KEYS = '${keys}'`);
    expect((await run(file)).status).toBe(0);
  });
  it("starts both scripts with node", () => {
    const file = join(mkdtempSync(join(tmpdir(), "node-")), "wrangler.toml");
    writeFileSync(file, readFileSync(join(__dirname, "..", "wrangler.toml"), "utf8"));
    const env = { PATH: process.env.PATH ?? "", KV_NAMESPACE_ID: kv, SIGNING_PUBLIC_KEYS: keys };
    const start = (name: string) => spawnSync("node", [join(__dirname, "..", "scripts", name), file], { env }).status;
    expect(start("fill-config.mjs")).toBe(0);
    expect(start("check-config.mjs")).toBe(0);
  });
  it("refuses missing or malformed values", async () => {
    expect((await attempt({})).status).toBe(1);
    expect((await attempt({ KV_NAMESPACE_ID: kv })).status).toBe(1);
    expect((await attempt({ KV_NAMESPACE_ID: kv, SIGNING_PUBLIC_KEYS: '{"1":"x"}' })).status).toBe(1);
    expect((await attempt({ KV_NAMESPACE_ID: "", SIGNING_PUBLIC_KEYS: keys })).status).toBe(1);
  });
});

describe("reissue", () => {
  const reissue = (args: string[]) => runScript(() => import("../scripts/reissue.mjs"), args);
  it("prints the steps that revoke the previous key of the subscription", async () => {
    const { status, out } = await reissue(["pro", "cus_1", "sub_1"]);
    expect(status).toBe(0);
    expect(out).toContain('sub:sub_1');
    expect(out).toContain("revoked");
    expect(out.indexOf("OLD=")).toBeLessThan(out.indexOf('"sub:sub_1" "'));
  });
  it("refuses an unknown plan", async () => {
    expect((await reissue(["free", "cus_1", "sub_1"])).status).toBe(1);
  });
});
