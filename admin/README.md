# Admin panel

A private page at `admin.gheymatapp.com` where the owner sees the customers of the paid API and gives free access, changes a limit, blocks, replaces a key, edits addresses or deletes an API account.

## Safety

- Cloudflare Access stands in front. The Worker checks the Access token itself on every request, page files included: signature, team, application, time and the owner's email.
- Every change needs a 6-digit code first. A code works once. Five wrong codes in a row, however slow, lock changes for 15 minutes, twice as long each next time up to a day, and leave a line in the history. A right one opens changes for 10 minutes, in this browser and for this person only.
- Every change is written to the history before it runs, and its result after. Entries are kept for a year. Deleting a customer removes their email and notes from the history.
- Without all four values below the Worker answers 503.
- It has no Stripe or Google key and no storage of the API. It can only call `AdminApi` (`api-pro-worker`) and `AdminUsers` (`account-mail`).
- Full keys are never shown, and a new key is only shown to the customer.

## Set up

1. Deploy `api-pro-worker` and `account-mail` first, then `npx wrangler@4.176.2 deploy` here.
2. In Cloudflare Zero Trust add a self-hosted application for `admin.gheymatapp.com` with one Allow policy for the owner's email.
3. Run `node scripts/setup.mjs` in your own terminal. It asks for the team domain, the application's AUD tag and the email, makes the authenticator key and saves `TEAM_DOMAIN`, `ACCESS_AUD`, `ADMIN_EMAIL` and `TOTP_SECRET` as Worker secrets.

Lost the authenticator: run the script again.

## Test

`node --test admin/test/*.test.js` from the repository root.
