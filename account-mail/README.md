# Account mail

A Cloudflare Worker that sends the password reset and email confirmation emails of the apps and the website in our own design. Browsers may call it only from `https://gheymatapp.com`. It asks Firebase for the link, puts its one-time code into a link to the website's `/account` page and sends the email through Resend. If Resend fails, or 90 emails went out in a day, a reset goes out as Firebase's plain email; for a confirmation the Worker answers 502 and the app asks Firebase itself. The API is in `CONTRACT.md` of Gheymat-iOS, "Languages and accounts" (D378).

## Limits

Per day: 5 emails for one address, 20 requests from one visitor, 90 designed emails in all (Resend's free plan allows 100). Change them in `wrangler.toml`. Quotas are kept under a SHA-256 of the address and are deleted after a day. The logs never hold an address, a link or a token.

## Secrets

Set each with `npx wrangler secret put <NAME>` from this folder:

- `RESEND_API_KEY`: a Resend key with sending access only, for `gheymatapp.com`.
- `FIREBASE_SA_EMAIL` and `FIREBASE_SA_KEY`: `client_email` and `private_key` of a service account of project `gheymat-6508d` whose only role is Firebase Authentication Admin.

## Deploy

Verify `gheymatapp.com` in Resend, set the three secrets, run `npx wrangler deploy` here, then ask for a reset in the app. Without the secrets the Worker answers 503 and the apps use Firebase's email.

## Test

`node --test account-mail/test/*.test.js` from the repository root.

## Admin entry

`entry.js` adds `AdminUsers` for the admin Worker in `admin/`, reached only through a service binding: the email and joining date of an account id, and the account id of a confirmed email. It only reads.
