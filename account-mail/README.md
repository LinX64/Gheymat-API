# Account mail

A Cloudflare Worker that sends the password reset and email confirmation emails of the apps and the website in our own design. Browsers may call it only from `https://gheymatapp.com`. It asks Firebase for the link, puts its one-time code into a link to the website's `/account` page and sends the email through Resend. If Resend fails, or 90 emails went out in a day, a reset goes out as Firebase's plain email; for a confirmation the Worker answers 502 and the app asks Firebase itself. The API is in `CONTRACT.md` of Gheymat-iOS, "Languages and accounts" (D378).

## Messages with photos

`POST /v1/account/message` sends Contact us or an idea with photos from a signed-in person to `support@gheymatapp.com`, with the photos attached. A reply goes to the address of the account, and the email says whether that address was confirmed. This Worker does not store the message or the photos. Resend, which sends the email, keeps it with its content for 30 days.

The JSON body:

- `id`: a UUID for this message.
- `idToken`: the Firebase ID token of the account.
- `kind`: `contact` or `idea`.
- `topic`: optional, one of `prices`, `alerts`, `pro`, `account`, `widgets`, `app`.
- `message`: 1 to 2000 characters after trimming.
- `lang`: up to 8 letters, digits, `-` or `_`.
- `appVersion`: up to 32 letters, digits, spaces or `._()+-`.
- `images`: 1 to 3 JPEG files in base64 without line breaks, each at most 700,000 bytes.

The whole body may be 3,000,000 characters; the other routes allow 8192.

It answers 200 `{ "ok": true }` once Resend has accepted the email. Otherwise `{ "error": ... }` with 400 (`id_invalid`, `kind_invalid`, `topic_invalid`, `message_invalid`, `lang_invalid`, `app_version_invalid`, `images_invalid`, `bad_json`), 401 `token_invalid`, 413 `too_large`, 429 `rate_limited` or 502 `send_failed`.

A retry with the same `id` and the same content is sent only once within 24 hours (Resend's `Idempotency-Key`). Any change (text, photos, topic, language, app version or the address being confirmed) needs a new `id`, or Resend may refuse it and the answer is 502.

## Dashboard codes

`entry.js` adds `AccountCodes` for the paid API, reached only through a service binding. Its one method, `send(email, code)`, mails a six-digit code to turn on two-step sign-in for the website dashboard and answers `{ ok }`. It looks nobody up and has no fallback: when Resend fails or the daily limit is used, `ok` is false.

## Limits

Per day: 5 emails for one address (code emails count separately, another 5), 20 requests from one visitor, 90 designed emails in all, code emails included (Resend's free plan allows 100). Messages with photos have their own quotas, 5 for one account and 10 in all, counted apart from account emails. Resend's 100 a day are shared, and its day runs from midnight UTC while a quota runs for 24 hours from its first use, so a busy day can still leave account emails without room. Retries and failed sends count. Change them in `wrangler.toml`. Quotas are kept under a SHA-256 of the address or the account id and are deleted after a day. The logs never hold an address, a link, a token, a message or a photo.

## Secrets

Set each with `npx wrangler secret put <NAME>` from this folder:

- `RESEND_API_KEY`: a Resend key with sending access only, for `gheymatapp.com`.
- `FIREBASE_SA_EMAIL` and `FIREBASE_SA_KEY`: `client_email` and `private_key` of a service account of project `gheymat-6508d` whose only role is Firebase Authentication Admin.

## Deploy

Deploy this Worker before the paid API, which binds to `AccountCodes`. Verify `gheymatapp.com` in Resend, set the three secrets, run `npx wrangler deploy` here, then ask for a reset in the app. Without the secrets the Worker answers 503 and the apps use Firebase's email.

## Test

`node --test account-mail/test/*.test.js` from the repository root.

## Admin entry

`entry.js` adds `AdminUsers` for the admin Worker in `admin/`, reached only through a service binding: the email and joining date of an account id, and the account id of a confirmed email. It only reads.
