# Paid data API Worker

Key-protected JSON API over derived rates, history and forecasts. Deploy is manual; nothing here deploys itself.

Setup
- `npx wrangler kv namespace create KEYS`, then put the id in `wrangler.toml`.
- Fill the `REPLACE_WITH_*` vars in `wrangler.toml` (signing public keys, Stripe Price IDs).
- Secrets, names only: `npx wrangler secret put STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET`, `GHEYMAT_PAYLOAD_KEY`.
- Stripe webhook endpoint: `https://data.gheymatapp.com/v1/stripe/webhook`, events `customer.subscription.updated`, `customer.subscription.deleted`, `invoice.payment_failed`.
- Revoke a key by setting `status` to `"revoked"` in its `key:<sha256>` KV record. Reads are cached up to 60 seconds.

Tests: `npm test`, `npm run typecheck`. `test/fixtures/sealed-vectors.json` must equal the generator output (checked by `pytest tests/test_sealed_vectors.py`).

Lost key or leaked key: `node scripts/reissue.mjs <plan> <cus_...> <sub_...>` prints a new key and the two `wrangler kv key put` commands; run them, then set the old key record to `revoked`.
