import { createHash, randomBytes } from "node:crypto";

const [plan, customer, subscription] = process.argv.slice(2);
if (!["starter", "pro", "business"].includes(plan) || !customer || !subscription) {
  console.error("usage: node scripts/reissue.mjs <starter|pro|business> <cus_...> <sub_...>");
  process.exit(1);
}
const key = `gdk_${randomBytes(32).toString("base64url")}`;
const hash = createHash("sha256").update(key).digest("hex");
const record = JSON.stringify({ plan, status: "active", stripeCustomer: customer, stripeSubscription: subscription, created: Math.floor(Date.now() / 1000) });
console.log(`key: ${key}`);
console.log(`npx wrangler kv key put --binding KEYS "key:${hash}" '${record}' --remote`);
console.log(`npx wrangler kv key put --binding KEYS "sub:${subscription}" "${hash}" --remote`);
console.log("Revoke the old key afterwards: set its record status to revoked.");
