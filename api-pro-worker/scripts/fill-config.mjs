import { readFileSync, writeFileSync } from "node:fs";

const file = process.argv[2] ?? "wrangler.toml";
const { KV_NAMESPACE_ID = "", SIGNING_PUBLIC_KEYS = "" } = process.env;

if (!/^[0-9a-f]{32}$/.test(KV_NAMESPACE_ID)) {
  console.error("KV_NAMESPACE_ID is missing or malformed");
  process.exit(1);
}
if (!/^\{("\d+":"[A-Za-z0-9+/]{43}="(,(?="))?)+\}$/.test(SIGNING_PUBLIC_KEYS)) {
  console.error("SIGNING_PUBLIC_KEYS is missing or malformed");
  process.exit(1);
}

const filled = readFileSync(file, "utf8")
  .replace("REPLACE_WITH_KV_NAMESPACE_ID", () => KV_NAMESPACE_ID)
  .replace('{"1":"REPLACE_WITH_BASE64_PUBLIC_KEY"}', () => SIGNING_PUBLIC_KEYS);
writeFileSync(file, filled);
