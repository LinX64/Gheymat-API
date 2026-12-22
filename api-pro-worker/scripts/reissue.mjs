import { createHash, randomBytes } from "node:crypto";

const [plan, customer, subscription] = process.argv.slice(2);
const ID = /^[A-Za-z0-9_]+$/;
if (!["starter", "pro", "business"].includes(plan) || !ID.test(customer ?? "") || !ID.test(subscription ?? "")) {
  console.error("usage: node scripts/reissue.mjs <starter|pro|business> <cus_...> <sub_...>");
  process.exit(1);
}
const key = `gdk_${randomBytes(32).toString("base64url")}`;
const hash = createHash("sha256").update(key).digest("hex");
const record = JSON.stringify({ plan, status: "active", stripeCustomer: customer, stripeSubscription: subscription, created: Math.floor(Date.now() / 1000) });
console.log(`key: ${key}`);
const revoke = "node -e 'let s=\"\";process.stdin.on(\"data\",d=>s+=d).on(\"end\",()=>console.log(JSON.stringify({...JSON.parse(s),status:\"revoked\"})))'";
console.log(`OLD=$(npx wrangler kv key get --binding KEYS "sub:${subscription}" --remote)`);
console.log(`npx wrangler kv key put --binding KEYS "key:${hash}" '${record}' --remote`);
console.log(`npx wrangler kv key put --binding KEYS "sub:${subscription}" "${hash}" --remote`);
console.log('if printf %s "$OLD" | grep -Eq "^[0-9a-f]{64}$"; then');
console.log(`  npx wrangler kv key get --binding KEYS "key:$OLD" --remote | ${revoke} > old-key.json`);
console.log('  npx wrangler kv key put --binding KEYS "key:$OLD" --path old-key.json --remote && rm old-key.json');
console.log("fi");
