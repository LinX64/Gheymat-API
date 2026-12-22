# Paid data API Worker

Key-protected JSON API over derived rates, history and forecasts. Deploy is manual; nothing here deploys itself.

Setup
- `npx wrangler kv namespace create KEYS`, then put the id in `wrangler.toml`.
- Fill the `REPLACE_WITH_*` placeholders in `wrangler.toml` (KV namespace id, signing public keys). `npm run deploy` runs `npm run check-config` first and stops while any remain. The Worker always calls the production Stripe host; the e2e run redirects it with `test/e2e/entry.ts`, which is never deployed.
- Secrets, names only: `npx wrangler secret put STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET`, `GHEYMAT_PAYLOAD_KEY`.
- Stripe webhook endpoint: `https://data.gheymatapp.com/v1/stripe/webhook`, events `customer.subscription.updated`, `customer.subscription.deleted`, `invoice.payment_failed`.
- Revoke a key by setting `status` to `"revoked"` in its `key:<sha256>` KV record. Reads are cached up to 60 seconds, so a revoked key can keep working for up to 60 seconds per Cloudflare location.
- Residual risk: a cancel or payment-failure event that arrives within about 60 seconds of a claim can miss the new `sub:<id>` record (a cached empty read) and is then recorded as seen, so the key stays active until a later subscription event reconciles it.
- Stripe is the source of truth. On `customer.subscription.updated`, `customer.subscription.deleted` and `invoice.payment_failed` the Worker re-fetches the subscription and sets the key from its current status: `active`/`trialing` is active, `canceled`/`incomplete_expired` is revoked for good, anything else is disabled. The plan follows the first item's price when it matches `PRICE_STARTER` or `PRICE_PRO`; an unknown price (Business, issued by hand) keeps the stored plan. A Stripe outage answers 500 so the event is retried. Events are deduplicated by `evt:<id>`.
- Claiming a key: the site creates a random nonce before checkout and sends it in the checkout body; the Worker stores only its SHA-256 in the Checkout Session metadata (`claim_hash`) and in the claim Durable Object keyed by the session id (24 hours), so a claim for an unknown session id or with a wrong nonce is refused before any Stripe call. The issued key is stored AES-GCM encrypted under a key derived from the nonce, which the Worker never stores. `POST /v1/checkout/claim` takes JSON `{"session_id", "nonce"}` and returns `{key, plan}`. The key is issued once; a retry with the same nonce inside 24 hours returns the same key, after that `410 already_claimed`. A wrong or missing nonce is `403 forbidden`. After issuing, the subscription is re-checked, so a cancel during the claim leaves the key disabled.
- Limits: checkout 10 per 10 minutes per IP (IPv6 by /64) with no global cap (a shared cap would let one client block every buyer); claim 60 per 10 minutes per IP; data endpoints check the key format before any store read and answer 429 after 60 failed (401/403) requests per minute from one IP. The daily quota is debited only after the feed loaded and the response is ready, so upstream failures cost nothing. The feed fetch times out after 5 seconds and the body is capped at 2 MiB.
- Residual risk: checkout is limited per IP only, so a distributed client can still create many Checkout Sessions. Add a Cloudflare rate-limiting rule on `POST /v1/checkout` (and a Turnstile check) in front of the Worker.
- Not done here (owner decision): Turnstile on checkout, a Cloudflare WAF rate-limit rule, serving a stale feed when the upstream is down.

API reference: `openapi.json` (OpenAPI 3.1) is served without a key at `GET /v1/openapi.json` (cacheable, CORS `*`). The four data endpoints answer browser CORS (preflight 204, `Vary: Origin`, no credentials) only for origins in `ALLOWED_ORIGINS`, so the docs' Try it out console works from the website. `test/openapi.test.ts` fails when routes, fields or error codes drift from `src`. The website keeps a copy at `public/openapi.json` (gheymat-website); copy this file there after every change.

Tests: `npm test`, `npm run typecheck`. `test/fixtures/sealed-vectors.json` must equal the generator output (checked by `pytest tests/test_sealed_vectors.py`).

Lost key or leaked key: `node scripts/reissue.mjs <plan> <cus_...> <sub_...>` prints a new key and the two `wrangler kv key put` commands; run them, the script also prints the steps that revoke the key the subscription had before.
