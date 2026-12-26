# Status

A Cloudflare Worker that checks our endpoints every 5 minutes and serves the result at `https://gheymatapp.com/live/status.json` for the website's status page.

## Rule: a new or changed endpoint updates the docs and the status

`endpoints.json` is the only list. Everything under `services` is checked and shown. Everything under `internal` is not shown and needs a short neutral reason; this repository is public.

To add an endpoint:

1. Update its docs (`api-pro-worker/openapi.json` for the paid API).
2. Add it to a service in `endpoints.json`: names in four languages, `method` and `path` as customers know them, `url` to check, and the `status` and `type` (`json` or `html`) that a plain GET without a key answers. Or add its route to `internal`.
3. Run `node --test status/test/*.test.js` from the repository root.

The tests fail when a route of this repository is missing from the list. They read `openapi.json`, `src/index.ts`, `src/account.ts` and `src/two-step.ts` of `api-pro-worker/`, the routes of `account-mail/index.js` and every `*/wrangler.toml`. A new wildcard or whole-host route in a `wrangler.toml` always fails: list it, or add it to `READ_FROM_CODE` in `test/routes.js` when its routes are read from code.

They do not notice a new method on a path that is already listed. They cannot see endpoints whose code lives elsewhere (Ask, Help, the contact form, the live website prices): add those by hand.

## Checks

- Every check is a GET, also for endpoints that customers call with POST. Those must refuse it with the listed status, so no check sends mail, asks a model or starts a payment. Never list a URL whose GET has a side effect.
- The status and content type must match exactly. Redirects are failures. A failed check is tried once more; the timeout is 8 seconds.
- The checks of Ask, Help, accounts, checkout and the contact form prove only that the endpoint answers. They do not prove that answers, mail, sign-in or payments work.
- `keyed` endpoints expect 401 without a key, which only proves that they are reachable. With the secret `STATUS_API_KEY` they must answer 200 with content. That takes 1,152 calls a day, so the key needs the Pro plan. A refused key (401, 403, 429) is `unknown`, not an outage.
- The price feed uses the scheduler's own window and freshness rule. Outside it the service is `paused`.
- `maxAgeSeconds` makes a 200 with an older `updatedAt` a failure while the same window is open. For the live website prices it is 18 minutes: 10 for the feed, 6 for the caches on the way, 2 spare. Outside the window only the answer itself is checked.
- Two failed checks in a row open an incident, dated at the first. The first good check closes it, so a price incident that is open when the window closes also includes the closed hours. `paused`, `unknown` and gaps over 15 minutes break the row.
- `ok` and `bad` count single endpoint checks per UTC day, so one failed check lowers the uptime without an incident. Missed checks stay missing. When the last check is over 15 minutes old, every state is `unknown`.

## Free plan

A round makes at most 31 of the 50 allowed subrequests, 6 at a time, then one read and one write in a single Durable Object. The Worker takes one of the 5 cron triggers an account may have.

## Deploy

1. Check in the Cloudflare dashboard that a cron trigger is free.
2. From this folder: `npx wrangler@4.176.0 deploy`.
3. Optional: `npx wrangler@4.176.0 secret put STATUS_API_KEY`. Paste the key at the prompt, never on the command line.
4. After 5 minutes open `https://gheymatapp.com/live/status.json`.

To undo, run `npx wrangler@4.176.0 delete`. This also deletes the recorded history.
