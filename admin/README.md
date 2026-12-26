# Admin panel

A private page at `admin.gheymatapp.com` where the owner sees the customers of the paid API and gives free access, changes a limit, blocks, replaces a key, edits addresses, turns off two-step sign-in or deletes an API account.

## Safety

- Signing in needs the owner's Google account and a 6-digit code. The Worker checks Google's token itself: signature, client, time, a one-time value kept in this browser, and the owner's confirmed email.
- The first Google account that signs in is remembered, so the same email on another Google account is refused until the setup runs again.
- Google comes first. A code is only looked at after that, so a stranger cannot trigger the lock.
- A sign-in lasts 8 hours. Signing out ends it on every device, and running the setup again ends all of them and clears a lock. Without one, only the sign-in page and its style files are served.
- Every change needs a 6-digit code from the last 10 minutes; the one from signing in counts. A code works once. Five wrong codes in a row, however slow, lock changes for 15 minutes, twice as long each next time up to a day, and leave a line in the history. A right one opens changes for 10 minutes, in this browser and for this person only.
- Every change is written to the history before it runs, and its result after. Entries are kept for a year. Deleting a customer removes their email and notes from the history.
- Without all three values below the Worker answers 503.
- It has no Stripe or Google key and no storage of the API. It can only call `AdminApi` (`api-pro-worker`) and `AdminUsers` (`account-mail`).
- A customer can get a name that only the owner sees. It is kept here, not in the API, and goes with the customer: at once when deleted here, otherwise the first time the complete list is opened 30 days or more after they were last seen in it. A list that is cut short removes nothing. Customers with the same email share one name.
- Turning off two-step sign-in for the website dashboard is for someone who lost both the phone and the recovery code. The owner types the address the message came from; the API compares it with the address stored when two-step was turned on, not with the current sign-in address. If they differ, the panel names the stored one: act only on a message from it. Customers without an account and waiting ones do not have the action. Someone whose key ended may be missing from the list: search for the complete email and the empty result offers the same action.
- Full keys are never shown, and a new key is only shown to the customer.

## Set up

1. Deploy `api-pro-worker` and `account-mail` first, then `npx wrangler@4.176.2 deploy` here.
2. The OAuth client "Gheymat Admin" exists in the Google Cloud project. To make a new one, add an OAuth client (web application) with the redirect address `https://admin.gheymatapp.com/signin` and put its client ID, which is public, in `wrangler.toml`. No client secret is used.
3. Run `node scripts/setup.mjs` in your own terminal. It asks for the email of the Google account, makes the authenticator key, shows it as a QR code on a Mac, and saves `ADMIN_EMAIL` and `TOTP_SECRET` as Worker secrets.

Lost the authenticator: run the script again.

## Test

`node --test admin/test/*.test.js` from the repository root.
