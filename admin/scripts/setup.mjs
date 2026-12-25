import { spawnSync } from "node:child_process";
import { createInterface } from "node:readline/promises";
import { encode, matchingStep } from "../totp.js";

const ask = createInterface({ input: process.stdin, output: process.stdout });
const TEAM_DOMAIN = (await ask.question("Cloudflare team domain (name.cloudflareaccess.com): ")).trim().replace(/^https:\/\//, "").replace(/\/$/, "");
const ACCESS_AUD = (await ask.question("Application Audience (AUD) tag: ")).trim();
const ADMIN_EMAIL = (await ask.question("Your sign-in email: ")).trim();
if (!/^[a-z0-9-]+\.cloudflareaccess\.com$/.test(TEAM_DOMAIN) || !/^[a-f0-9]{64}$/.test(ACCESS_AUD) || !ADMIN_EMAIL.includes("@")) {
  console.error("One of the values does not look right. Nothing was saved.");
  process.exit(1);
}
const TOTP_SECRET = encode(crypto.getRandomValues(new Uint8Array(20)));
console.log(`\nAdd this key to your authenticator app (name: Gheymat Admin, type: time based):\n\n${TOTP_SECRET.match(/.{4}/g).join(" ")}\n`);
const code = (await ask.question("Code the app shows now: ")).replace(/\s/g, "");
ask.close();
if ((await matchingStep(TOTP_SECRET, code, Date.now())) === null) {
  console.error("That code does not match. Nothing was saved. Delete the entry in the app and start again.");
  process.exit(1);
}
const saved = spawnSync("npx", ["--yes", "wrangler@4.176.2", "secret", "bulk"], {
  cwd: new URL("..", import.meta.url),
  input: JSON.stringify({ TEAM_DOMAIN, ACCESS_AUD, ADMIN_EMAIL, TOTP_SECRET }),
  stdio: ["pipe", "inherit", "inherit"],
});
console.log(saved.status === 0 ? "Saved. Clear this window now." : "Cloudflare did not save the values.");
process.exit(saved.status ?? 1);
