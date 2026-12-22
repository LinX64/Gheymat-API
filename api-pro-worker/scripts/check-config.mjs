import { readFileSync } from "node:fs";

const file = process.argv[2] ?? "wrangler.toml";
if (readFileSync(file, "utf8").includes("REPLACE_WITH")) {
  console.error(`${file} still contains REPLACE_WITH placeholders`);
  process.exit(1);
}
