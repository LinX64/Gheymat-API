import { spawnSync } from "node:child_process";
import { createInterface } from "node:readline/promises";
import { encode, matchingStep } from "../totp.js";
import { qr } from "./qr.mjs";

const ask = createInterface({ input: process.stdin, output: process.stdout });
const ADMIN_EMAIL = (await ask.question("Email of the Google account you will sign in with: ")).trim();
if (!/^[^\s@]+@[^\s@]+$/.test(ADMIN_EMAIL)) {
  console.error("That does not look like an email. Nothing was saved.");
  process.exit(1);
}
const TOTP_SECRET = encode(crypto.getRandomValues(new Uint8Array(20)));
const picture = qr(`otpauth://totp/Gheymat%20Admin?secret=${TOTP_SECRET}&issuer=Gheymat%20Admin`);
if (picture) console.log(`\nScan this with your authenticator app:\n\n${picture}`);
console.log(`\n${picture ? "Or type this key by hand" : "Add this key to your authenticator app"} (name: Gheymat Admin, type: time based):\n\n${TOTP_SECRET.match(/.{4}/g).join(" ")}\n`);
const code = (await ask.question("Code the app shows now: ")).replace(/\s/g, "");
ask.close();
if ((await matchingStep(TOTP_SECRET, code, Date.now())) === null) {
  console.error("That code does not match. Nothing was saved. Delete the entry in the app and start again.");
  process.exit(1);
}
const saved = spawnSync("npx", ["--yes", "wrangler@4.176.2", "secret", "bulk"], {
  cwd: new URL("..", import.meta.url),
  input: JSON.stringify({ ADMIN_EMAIL, TOTP_SECRET }),
  stdio: ["pipe", "inherit", "inherit"],
});
console.log(saved.status === 0 ? "Saved. Clear this window now." : "Cloudflare did not save the values.");
process.exit(saved.status ?? 1);
