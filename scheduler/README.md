# Publish scheduler

A Cloudflare Worker that is the only thing that starts the publish workflow, on a one-minute cron. It also starts the nightly report, the day record, the range record of the live test and the Invest record. Each minute it checks whether a publish run is already active and whether the publishing window is open. If no run is active and the window is open, it dispatches the publish workflow. In the day window it also queues one run behind the run in progress, so the next one starts as soon as that one ends. Otherwise it does nothing.

The workflow's own window step stays authoritative. It still decides whether to publish, so the Worker only starts runs; it never publishes on its own.

## Why

GitHub's scheduler fires rarely, so a self-starting chain could go quiet for long stretches. The Worker's cron runs every minute and starts a run whenever the window is open and none is active. Runs never start each other, and a run outside the window just ends. Only a run that published nothing ends red. After one red run the Worker waits 2 minutes, so a single hiccup leaves no long gap. After two in a row it waits 10 minutes. A channel alarm alone (one channel failed 5 times in a row) keeps the run green, so publishing continues.

## Shape

- Scheduled handler only. There is no public URL: `workers_dev` is off.
- Files: `index.js` (the handler), `wrangler.toml` (cron trigger and settings), `package.json` (module type only, no dependencies), `test/scheduler.test.js` (node tests), and this README.
- The window logic is kept in sync with `tools/cadence.py`. `tests/make_window_cases.py` generates `tests/fixtures/window_cases.json` from `cadence.in_window`, and both `pytest` (`tests/test_window_fixture.py`) and `node --test scheduler/test/*.test.js` check the Worker against that same fixture. Regenerate the fixture after any change to the window rules.

## Schedule

All times are Tehran time.

| When | What |
| --- | --- |
| Saturday to Wednesday 08:00-17:00 | day window |
| Thursday 08:00-13:00 | day window |
| Friday | day window off |
| 03:00, 06:00, 18:30, 20:30, 22:00 and 23:30, every day | short run, 5 minutes (:00 to :04:59) |
| 09:00, 12:00 and 15:00, Friday only | short run, 5 minutes |
| 00:30 | range record dispatch |
| 01:00 | report dispatch |
| 01:30 | day record dispatch |
| 02:00 | report retry |
| 03:30, 05:30 | day record retries |
| 06:30 | range record retry |
| 09:11 | Invest record dispatch |
| 11:11 | Invest record retry |

## Short runs and the nightly report

- A short run is a 5-minute slot. Inside a slot the Worker dispatches the publish workflow like it does in the day window, and the run serves its normal few minutes. Slots are the `NIGHT_SLOTS` and `FRIDAY_SLOTS` constants in `index.js` and `tools/cadence.py`.
- At 01:00 and 02:00 (the first minute of each hour) the Worker dispatches the report workflow named by `REPORT_WORKFLOW` (default `report.yml`) on the same ref with the same token, and returns `report-dispatched`. It does this whatever the publish window says. The report is named after the trading day that just ended (the Tehran date 8 hours earlier), so both attempts share one name and the second is a safety net. The report workflow keeps its own crons as a backup.
- At 01:30, 03:30 and 05:30 the Worker dispatches the same workflow with the input `job: day-record` on `RECORD_REF`, and returns `record-dispatched`. A day that is sealed already is left alone, so the retries only matter when the first run failed. After 08:00 the day can still be sealed by hand until midnight, but its forecast is marked late. `RECORD_REF` must be a branch whose `report.yml` has the `day-record` job.
- At 00:30 and 06:30 the Worker dispatches the workflow `RANGE_WORKFLOW` on `RANGE_REF`, a study branch that never merges, and returns `range-dispatched`. It seals the next trading day's ranges for the live test. Only the first file of a day counts, so the second run matters only when the first one failed. On nights with nothing to seal it says so and ends green. The test ends on 30 September 2027; after 1 October remove `RANGE_SLOTS` and both settings together.
- At 09:11 and 11:11, every day, the Worker dispatches the report workflow on `REF` with the input `job: suggestion-record`, and returns `invest-dispatched`. In the day window that minute starts no publish run; the next minute does. The job runs only while the repository variable `SUGGESTION_RECORD` is `on`, otherwise the run ends as skipped. A day that is stored already is left alone. The workflow keeps its own crons as a backup.
- The report judges only the day window and skips when a short-run slot is active or starts within 15 minutes.

## Behaviour

- Inside the window (day window or a night slot), each minute: if any run of the publish workflow is active (created in the last 10 minutes and not completed), do nothing (`active`).
- In the day window, if the only open run has started and the last finished run did not fail, dispatch one more (`queued`). The workflow runs one at a time, so it waits for the current run. Nothing is queued behind a red run, but a run that was already waiting still starts. The backoff below applies once that one has ended red too.
- If the newest run ended red or timed out, wait (`backoff`): 2 minutes after a single failure, 10 minutes when the run before it failed too. That way a persistent failure does not become one red run a minute.
- Otherwise dispatch the workflow on `master` (`dispatched`). Outside the window it makes no calls (`closed`).
- Any `error:*` result makes the cron invocation fail, so it shows as a failure in the Worker's Cron Events. `error:401` or `error:403` usually means the token expired.
- In the day window, from 10 minutes after opening, the Worker also reads the public file at `FEED_STATUS_URL`. When its `generatedAt` is more than 10 minutes old the minute fails with `error:feed-stale`, and with `error:feed-unreachable` when the file cannot be read. This is the only check from outside the publish runs. It never starts or stops a run.
- `HOURS` in `wrangler.toml` mirrors the repository variable `GHEYMAT_HOURS`. Change both together.

## Owner steps

The agent cannot do these steps. Run them yourself.

1. Confirm the Cloudflare account has a free cron trigger slot. The free plan allows 5 cron triggers per account.
2. Create a fine-grained GitHub token: resource owner `LinX64`, only the repository `Gheymat-API`, repository permission Actions read and write (Metadata read is added automatically), and an expiry date. Put the expiry in your calendar.
3. From `scheduler/`, run `npx wrangler@4.176.0 login`, then `npx wrangler@4.176.0 deploy`.
4. Copy the token, then run `pbpaste | npx wrangler@4.176.0 secret put GH_DISPATCH_TOKEN`, then clear the clipboard. Never type the token on a command line and never commit it.
5. In the GitHub Actions tab, check that runs with the event `workflow_dispatch` appear when no run is active. In the Cloudflare dashboard, open the Worker's logs or Cron Events and check for `active`, `queued`, `dispatched` or `backoff` each minute inside the window.
6. Renewal: when the token expires the Worker reports `error:401`. Create a new token and repeat step 4.
7. Rollback: run `npx wrangler@4.176.0 delete`. Nothing else starts the publish workflow, so start it by hand (`workflow_dispatch`) until the Worker is back.
