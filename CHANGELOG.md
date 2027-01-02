# Changelog

## Unreleased

Photos in messages, for a coming iPhone version. The code is on `master` with 3.8.0, but the mail service is deployed by hand and is not deployed yet.

- `POST /v1/account/message` of the mail service emails a signed-in person's message with 1 to 3 photos to support. It has its own daily limits.

## 3.10.0 (2027-01-02)

More updates after hours, and news that stays. No client changes needed.

- Short publish runs also at 03:00, 06:00, 18:30 and 22:00 Tehran every day, and at 09:00 and 15:00 on Fridays. The new times take effect with the next scheduler deploy.
- News found in a short run is saved at the end of that run. Before, the next short run started from an older copy and lost it. When no publish followed the news, it is also sent to the app.
- A story on topic ranks higher while it is new: up to 2 extra points that fade over 6 hours. The ranking version is 4.

## 3.9.0 (2026-12-31)

Every car has a picture. Installed apps keep working and need no update.

- A car without a photo takes a drawing of its body type (sedan, hatchback, SUV, pickup or van; SUV when the type is unknown), also when the car is new in the feed. Its entry in `photos` has `"drawing": true`, the author "Gheymat" and the licence "Gheymat drawing".
- `v1/markets` leaves out a price whose source has stopped, instead of showing an old one.
- A failed daily report can run again, and a publish failure is written in the log.

## 3.8.1 (2026-12-30)

Oil and gas prices on the Markets page are hours old at most on trading days, no longer days. Installed apps need no update.

- `v1/markets` takes `brent`, `wti` and `natgas` from the contract prices already used in Invest when all three are there and newer than the official daily prices; `credit` names the source in use. The shape is unchanged.

- The live check at the end of each publish run also reads the Invest facts.

## 3.8.0 (2026-12-30)

The price host serves round country flags as images. Installed apps keep working and need no update.

- `/icons/flags/1/<cc>.png` serves 198 flags as 160 x 160 PNG files with a transparent corner, where `<cc>` is the two-letter code of the flag emoji. They are cached for a year; a changed drawing gets a new folder number.
- Every rate carries `icon`, the address of its picture: a path in the feed, a full URL in the paid API (rates and history), and `null` for gold, coins and crypto, which have no picture yet.
- The drawings are from Circle Flags (MIT licence).

## 3.7.0 (2026-12-30)

Invest says every day which way the AI leans. Installed apps keep working and need no update.

- The AI names a direction for each coin, also on an unclear day, and says so when the sign is weak. Until now it was told that no view is right on most days, so every coin showed "No view".
- When the chart and the news lean the same way, the apps show "Both up" or "Both down". When they differ, they show "Disagree". A coin without news that matters can still show "No view".
- A buy or sell idea with prices still needs two clear or strong answers. Weak signs never count in the track record.
- News from a single outlet stays hidden, also when it is weak.
- The questions changed, so the track record starts again with this version. The number of AI calls and the monthly cap are unchanged.
- The check of the live documents is a step of the "Publish prices" job. A problem is a warning and no longer a failed run.

## 3.6.1 (2026-12-30)

Every coin in Invest shows an answer of the AI. Installed apps keep working and need no update.

- A coin without a usable answer today shows its last one, with the day it was given, for about three days. An older idea comes back only while it is still open.
- The two price sources of a coin may differ by up to 0.6% over a day and 1% in the last hour, in place of 0.3% and 0.5%. The old limits left Solana without an answer.
- A card text a little over the asked length is shown and no longer loses the whole answer. The AI is still asked for the same short texts, and no rule about promises or numbers is looser.
- A new version of the document reaches the apps the same day and keeps the answers of that day.
- The live check counts the answers and names a coin without one as a problem.
- The checks changed, so the track record of the ideas starts again with this version. Costs and the monthly cap are unchanged.

## 3.6.0 (2026-12-29)

AI assistants can read prices from the paid API with an API key.

- `POST /v1/mcp` is a Model Context Protocol endpoint with three read-only tools: current prices, daily history (1 to 365 days) and forecast. Claude Code and Cursor connect with the key as a Bearer header; the setup lines are in the Worker's README.
- A tool call follows the same rules as the REST endpoints and costs one request of the daily limit. Without a valid key no data is served.
- The status page shows the new endpoint.

## 3.5.0 (2026-12-29)

World markets in Invest get fresh oil, gas and copper prices and candles. Installed apps keep working and need no update.

- Brent, WTI, natural gas and copper are priced from hourly candles of a new free source. These rows say `futures`: they are contract prices that follow the market, not the official spot price. If the source is silent, older than 4 days or out of a plain range, the rows are as before.
- Markets the source lists carry `frames` (`1h` up to 168 candles, `1d` up to 60) when its last price is within 5% of the row's own price. A second source behind a chart is named in the new optional `chart_credit`.
- Daily series of metals and energy are filled with the source's weekday closes, up to 400 days.
- The Worker bundle and deploy steps no longer print the Worker settings into the public log.
- The live check prints the number of hourly candles per market.

## 3.4.4 (2026-12-29)

Invest shows more of what the AI found, and the markets document carries more. Installed apps keep working and need no update.

- A chart answer whose card text cannot be shown may be asked once more with the same request. No check is looser. The worst day costs 1.05 dollars in place of 0.59, and the monthly cap is unchanged.
- When an analyst itself sees nothing, its view carries its line, its reasons (news reasons with their sources) and what would change its mind. A weak up or down view is still sent empty.
- Forex keeps up to 400 daily points in place of about 63.
- A metal with no saved close yet still shows its change, taken from today's row.
- The manual live check tells, per market, the length of its series, a missing change and absent markets.
- The checks, the prompt and the rules did not change, so the track record of the ideas continues.
- Library updates: wrangler 4.177.0, @noble/curves 2.5.2, @cloudflare/workers-types 5.20261223.1.

## 3.4.3 (2026-12-28)

One bad reason no longer loses the whole answer of the AI in Invest. Installed apps keep working and need no update.

- A reason that breaks a text rule is dropped and the rest of the answer stays. An up or down view still needs a reason for it and one against it, and no text rule is looser.
- The daily check names the text, the language and the rule that was broken. It never prints a verdict or an answer text.
- The checks changed, so the track record of the ideas starts again with this version.

## 3.4.2 (2026-12-28)

The daily check of the Invest ideas says why the AI gave no answer. Installed apps keep working and need no update.

- For a coin without an answer, the log prints the failure code of the chart and news answers. It never prints a verdict or an answer text.
- The prompt, the checks and the record do not change, so the track record continues.

## 3.4.1 (2026-12-28)

The form of the approval switch for the AI ideas in Invest. Installed apps keep working and need no update.

- The switch now names who approved the ideas, the owner or a legal check, and the wording version is `w2`.
- The texts say that AI writes the ideas, that no person checks them and that you can lose all your money.

## 3.4.0 (2026-12-27)

The server side of the Invest ideas, still hidden, and a public service status. Installed apps keep working and need no update.

- The Invest suggestions document has a new part for two AI analysts, one for the chart and one for the news. It stays empty until it is approved, and the paid model is off. The daily record starts again with this version.
- Each news outlet gets a fair share of the headlines, and an outlet can be limited to titles that name a coin.
- A status Worker checks every public endpoint and serves the result for the status page.
- A manual job tells whether the live Invest, brief, clearing and messages documents are fresh and complete. It prints ages and gaps only.

## 3.3.1 (2026-12-27)

More reliable Invest and news documents, and more car specs. Installed apps keep working and need no update.

- A new daily Invest document goes out with the next price build. It no longer waits for the half-hourly documents.
- The news overview keeps its valid points when one point is rejected, and the log says why a summary was rejected.
- Daily closes for silver, platinum, palladium and copper are restored from the published document when the saved state is lost.
- Specs for 80 more cars.

## 3.3.0 (2026-12-26)

More real market data for the Invest tab. Installed apps keep working and need no update.

- A new feed document has metals, energy, currency pairs, currency strength, the crypto fear and greed index, and the dates of central bank meetings and US reports. Each value names its source.
- Metal prices seen while the market is closed keep the date of the last session. Daily closes for silver, platinum, palladium and copper are recorded from this release on, so their change and chart start a few days later.
- Energy prices keep 400 days of history.
- `INVEST_MARKETS_SHOW` turns the document on and off. When it is off, the document is removed.

## 3.2.4 (2026-12-26)

Optional two-step sign-in for the website dashboard. Installed apps keep working and need no update.

- Customers can turn on two-step sign-in for the website dashboard: an emailed code to set it up, an authenticator app, and a recovery code. It does not cover the apps. `TWO_STEP` turns new setups on and off.
- The account mail Worker can send that code, and the admin panel can turn two-step sign-in off for a customer who lost their phone and recovery code. Both are deployed by hand, the mail Worker before the paid API.
- The Telegram channel uses the same name as the app, Gheymat AI, and the name is set together with the description.
- The publish script no longer writes its own keys to its output. GitHub already hides them.

## 3.2.3 (2026-12-26)

Clearer publish runs and small admin panel fixes. Installed apps keep working and need no update.

- A publish run shows one clear line for each publish, folds the details, and has a table on the run page. Runs in the list say what they do.
- The daily report keeps 4 backup timers instead of 28. The scheduler starts it.
- Pull request checks finish sooner: the mail tests no longer wait in real time.
- A quiet publish run also sends no live price pushes or price alerts.
- The admin panel shows customer names, and its setup shows a QR code for the sign-in app. It is deployed by hand.

## 3.2.2 (2026-12-26)

Free access, custom limits and blocks per customer. Installed apps keep working and need no update.

- A private admin panel for the owner (`admin/`), behind Google sign-in and a 6-digit code. It is deployed by hand.
- The paid API can give a customer free access, a custom limit or a block, and can list customers for a private admin Worker. Nothing changes for customers without one of these.
- `GET /v1/account` says when a customer is blocked.
- The account mail Worker has a private, read-only entry for the admin panel. It is deployed by hand.
- Pull requests start three jobs instead of six. The mutation check tests the changed lines after a merge to develop and everything once a week, and one job does the security scan.
- A manual publish run can be started as quiet: it publishes at any hour and posts nothing to the channels.
- The paid API deploys by itself after a release, once its tests pass.

## 3.2.1 (2026-12-26)

More car photos. Installed apps keep working and need no update.

- Added photos for 6 more cars, each with its credit.

## 3.2.0 (2026-12-25)

Invest and accounts follow-up. Installed apps keep working and need no update.

- The unpublished suggestions document can carry 400 daily closes for each market and the rules behind the confidence level. It stays off.
- The paid API can hand a buyer who closed the page before getting the key that key from the account. The website follows with its own release.
- A signed-in buyer who leaves the checkout returns to the account page.
- Deleting an account checks the current paid subscription and those replaced from this version on, and then ends their keys.
- Linking a key closes an open checkout of the account first.
- The website can ask for the designed confirmation and password emails too, and the links in them open the website's own page.
- Bank transfer times are corrected, and the list of public holidays is filled in.
- The scheduler starts the private record of market ideas at 09:11 Tehran time, with one retry. It takes effect with the next scheduler deploy.
- That record runs on free price data only. The paid model is asked only when its own switch, `SUGGESTION_AI`, is on; without it there are no ideas.

## 3.1.0 (2026-12-25)

Accounts release for the paid API. Installed apps keep working and need no update.

- The paid API gets accounts: sign-in with the app's account, a free trial key of 5 requests, key replacement and linking, an IP allow-list, usage history, a billing link and account deletion. The website shows them after its own release, and buying without an account keeps working.
- Deleting an account clears its usage counters within about an hour. The mark that a mailbox used its free trial expires after 12 months.
- The scheduler starts the nightly range record of the live test, with one retry.
- Cars can carry their body type and fuel. A value is left out when no source states it.
- Cars can carry a brand and a model name in English and Persian, and the document lists the brands in use.
- Added photos for 28 more cars, each with its credit. Two photos that showed another version of an electric car are gone.
- Added a private record of market ideas with fixed rules for scoring. It is off by default and publishes nothing.
- Two Invest documents can be published from that record, each behind its own switch. Both are off.

## 3.0.0 (2026-12-25)

Forecast and quality release. Installed apps keep working. Apps show the new range, car photos and car specs after an update.

- Added a price range for the next trading day, for currencies and coins. It covers about 4 days in 5 on past data and gives no middle price. No range is made over a Friday or from a closed day.
- Added USD Coin to the crypto prices, with history. It gets no forecast, because its price is tied to the dollar.
- The publish log says how many energy and metal rows are published.
- Publish runs install the deploy tool from the saved downloads first, so a slow package registry delays them less.
- Security problems can be reported privately. See `SECURITY.md`.
- The scheduler reports an error when the public feed is more than 10 minutes old in open hours. It takes effect with the next scheduler deploy.
- The scheduler waits 2 minutes instead of 10 after a single failed run. It takes effect with the next scheduler deploy.
- The scheduler starts the nightly day record, with two retries. It takes effect with the next scheduler deploy.
- The nightly report says which share of publishes in open hours had the price sources in agreement, over up to 30 days.
- Cars can carry confirmed specs. The car document adds only the values an open source states, with a credit list for the sources.
- Cars can carry a photo. The car document lists each photo once with its author, licence and source, and the images are served from the feed host with a one year cache.
- The Telegram bot can post a picture announcement.
- The message step no longer receives the signing key. It only opens documents.
- Weekly forecasts are stricter: some codes now show today's price as the middle.
- Added private accuracy checks. They change no published price or forecast.
- First car and metal values must be plausible, and large metal moves are confirmed first.
- Publish runs serve for longer, and the feed can be published once from another machine.
- Winter icon for the channel and stories.
- Every Python, JavaScript and TypeScript file is linted, and every file has a minimum test coverage.
- Each program receives only the keys it reads.
- Workflows are combined into three files and pull requests show three checks. Scheduled and manual channel jobs now need the repository variable `TELEGRAM_CHANNEL_ENABLED`.

## 1.16.1 (2026-12-24)

Message release. No client changes needed.

- Added the Christmas offer to the in-app messages. It expires on 6 January.

## 1.16.0 (2026-12-24)

Coverage and reliability release. No client changes needed.

- Added three currencies: Kyrgyz som, Turkmen manat and Syrian pound.
- Added optional car, car history, energy and metal documents. Apps show them after an update.
- Prices are held for a short time when inputs disagree, and slow inputs now have time limits.
- Publish runs start faster and failures are reported.
- Added a mutation check and stronger tests.

## 1.15.0 (2026-12-23)

Groundwork release. No client changes needed.

- Added long history rebuild, coin history with weekly ranges and server-side price alerts. All are switched off.

## 1.14.2 (2026-12-23)

Channel and history release. No client changes needed.

- Telegram price posts go out at most once every 2 hours instead of every 6.
- Long history no longer shows dollar prices as other currencies before 2018.

## 1.14.1 (2026-12-23)

Faster publishing release. No client changes needed.

- Price updates no longer wait for the periodic history and forecast step during the day.

## 1.14.0 (2026-12-23)

News effects release. No client changes needed.

- News items with a high-confidence effect now publish it, so price-moving stories show in the apps. Only newly summarised stories carry it.
- Paid API: the daily quota is checked before data is loaded, and subscription updates are applied in one place.
- Paid API Worker: deploys from master through a checked workflow that waits for approval.
- Faster pull request checks and dependency updates.

## 1.13.0 (2026-12-23)

Forecast record release. No client changes needed.

- Forecasts: every published forecast is scored, including crypto, and its basis is kept.
- The private forecast record has a durable encrypted copy that can be brought back in a publish run.
- Range tallies count only finished forecasts.
- Unusable archived prices are skipped.

## 1.12.0 (2026-12-23)

Hardening and news release. No client changes needed.

- Checks: each test file can run on its own, a coverage floor is enforced, and the deploy tool gets weekly dependency updates.
- Paid API: lookups for unknown codes count toward the daily limit.
- Publisher hardening: hash-locked dependencies, price messages sent after the deploy, and time limits on the story step.
- Telegram price posts go out at most once every 6 hours, so app posts stay visible.
- The pinned Telegram welcome post leads with the AI explanation, alerts and the download buttons.
- Price inputs and published documents are validated more strictly, and unusual moves between the main price inputs are confirmed before they are published.
- News items can carry an optional `stateMedia` flag, set per feed in the private feed list.
- The daily brief can carry a short AI summary of the headlines, in English and Persian.
- News items and summary points can carry a small source icon, fetched by the publisher.
- Each publish draws a 1080x1920 price picture (dollar, euro, pound, lira) at `social/rates-<UTC hour>.jpg` for the Instagram story. Prices older than 30 minutes draw nothing.
- The Instagram price story posts at about 12:00 and 20:30 Tehran time through the Instagram API. It stays off until the `INSTAGRAM_TOKEN` secret is set.
- Carried state can be keyed from a new server-only secret, `GHEYMAT_STATE_KEY`; existing state is read and moved over.
- News archive, summary and icon state are stored encrypted, and the icon fetch and paid API checks are tighter.

## 1.11.0 (2026-12-22)

Data and news release. No client changes needed.

- The encrypted news log keeps the context needed for blind labelling; rows logged earlier are left out of the export.
- Crypto market data: optional rank, market cap and supply, refreshed once a day.
- Crypto daily history has a fallback when the usual fetch returns nothing.
- News reads an additional optional feed list and allows up to 80 feeds.
- The daily report checks crypto history quality.
- CI prints Python line coverage.
- `v1/messages`: sealed in-app messages (offer, new, notice) in English and Persian, published on every build from `tools/messages.json`.

## 1.10.0 (2026-12-22)

Crypto data release. Clients unchanged (iOS 2.1.0, Android 2.1.1 on api.gheymatapp.com).

### Added
- `v1/crypto/markets`: USD and toman price, 24h change, high, low and volume (one exchange feed, not the whole market) per crypto code.
- Next-week estimates for crypto codes with enough price history and a price of at least 0.01 dollars or toman, listed in `forecastCodes`.
- Crypto daily history reaches up to 1500 days; sub-dollar prices keep six significant digits.
- 11 optional crypto rows quoted in dollars (sol, doge, ton, trx, ada, link, dot, avax, atom, xlm, sui), priced from one USD ticker call per iteration. They are absent when the call fails and never count toward the publish floor.
- Optional `usdPrice` on crypto rows with a USD ticker price, and `tomanPrice` on dollar-quoted crypto rows (dollar price times the feed's own Tether toman price). Existing fields are unchanged.
- 13 computed currencies from the converter table: GEL, UZS, TJS, KZT, PHP, VND, PKR, BDT, RON, BGN, ISK, BRL, ARS.
- 32 more optional dollar-quoted crypto rows (about 50 coins in total), priced from the same single USD ticker call.
- Daily and long history for the new crypto codes.
- Crypto prices now combine three free sources, so one failing source no longer drops rows.
- The rates fingerprint, the push hint and Telegram posts are unaffected: the new rows and fields are added after the fingerprint is taken.

### Changed
- Telegram price posts show each price in bold.

## 1.9.5 (2026-12-12)

Telegram and domain patch. Clients unchanged (iOS 2.0.2, Android 2.0.2 on api.gheymatapp.com); no document shape changes; feed unchanged.

### Changed
- Telegram price posts go out only when a price really changes: the dollar or Emami coin moves, or 18k gold moves at least 0.5% from the last post. 18k gold jitters by a few thousand toman between fetches, and that alone no longer posts every 6 minutes.
- Live notify posts to api.gheymatapp.com; api.gheymat.pl keeps serving the same routes for installed older builds.

## 1.9.4 (2026-12-10)

Telegram channel patch for the 1.9 wave. Clients: iOS 1.9.0 (build assigned by App Store Connect), Android 1.8.0 (build 8). No document shape changes; feed unchanged.

### Added
- Channel posts as HTML with a bold title, hashtag and channel handle; store links as inline buttons; 15 rotating tips (#81).
- Automatic release announcements: once the same version is live on both stores, one post with the Persian release notes and update buttons; `detect` and `dry` modes for checking without posting (#81).

### Changed
- Rates post uses HTML with download buttons (#81).
- Channel description lists every device and links the App Store, Google Play and the website (#93).

### Fixed
- Posts go to the renamed channel handle (#91).

## 1.9.3 (2026-12-09)

Publisher patch for the 1.9 wave. Clients: iOS 1.9.0 (build assigned by App Store Connect), Android 1.8.0 (build 8). No document shape changes.

### Added
- Telegram channel rates post from each publish iteration: dollar, 18k gold gram and Emami coin with the Tehran fetch time, one of twelve rotating app and Pro pitches, and the store links. At most one silent post per 5 minutes, none when the three values are unchanged; master runs only (#88).

### Fixed
- Signal reasons and changes never show a negative zero ("-0.0%") for a tiny weekly fall (#86).

## 1.9.2 (2026-12-05)

Feed patch for the 1.9 wave. Clients: iOS 1.9.0 (build assigned by App Store Connect), Android 1.8.0 (build 8). No document shape changes.

### Changed
- Forecast `track` holds one entry per Saturday-to-Friday week (the first resolved forecast made that week) for the last 12 weeks, instead of one per day, so the app's "last 12 weeks" strip covers real weeks. At the switch the daily entries that were not the first of their week drop out once: the strip starts with one or two cells and gains one a week, and the newest entry moves back once, which can post one extra verdict alert on iOS (#78).

## 1.9.1 (2026-12-05)

Feed patch for the 1.9 wave. Clients: iOS 1.9.0 (build assigned by App Store Connect), Android 1.8.0 (build 8). No document shape changes.

### Added
- Evaluation-only forecast range variants, scored every night against the published method by the pre-registered switch rule; one registered challenger decides the verdict (#75).

### Changed
- Unknown forecast method names raise instead of falling back to another band (#75).

### Fixed
- The daily accuracy report evaluates every night even without the export key; only the encrypted export needs it. Its summary also counts live forecasts above and below the range (#75).

## 1.9.0 (2026-12-03)

Feed for the 1.9 Pro wave. Clients: iOS 1.9.0 (build assigned by App Store Connect), Android 1.8.0 (build 8). Wire shapes only gain a document; existing documents are unchanged.

### Added
- Sealed bank transfer times document (`v1/ai/clearing`): Paya cycle times, the Satna cut-off, weekday rules, closed weekdays and upcoming holidays, from `tools/clearing_schedule.json`; clients compute the schedule on device in Tehran time (#72).

## 1.8.1 (2026-11-26)

Feed patch for the 1.8 wave. Clients: iOS 1.8.1 (build assigned by App Store Connect), Android 1.8.0 (build 8). No document shape changes.

### Added
- Short publish runs at 20:30 and 23:30 Tehran every night and at 12:00 on Fridays, started by the scheduler; the day window is unchanged (#67).
- The scheduler starts the daily report at 01:00 Tehran with a retry at 02:00; the report is named after the trading day that just ended (#67).
- One daily line in the run log with how many news sources failed every fetch, by index number only (#68).
- Brief sentences for a record close or a sharp weekly move of 18k gold and the Emami coin; a record needs at least 250 closes (#69).

### Changed
- Headlines with a topic word always rank ahead of headlines without one (#68).
- A run that is red only because of a channel alarm now ends green, so the other channels keep publishing; the slow-lane and build alarms open an alert issue (#66).

## 1.8.0 (2026-11-25)

Feed for the 1.8 wave. Clients: iOS 1.8.1 (build assigned by App Store Connect), Android 1.8.0 (build 8). Wire shapes only gain documents and optional fields that both clients already decode.

### Added
- Forecast track record filled from live results, and a `confidence` field on each forecast (`normal` or `low` with factual reasons) (#48, #50).
- Dated headline archive document `v1/ai/news-archive` (#57).
- Gold and coin daily closes, including gram, mithqal and ounce histories (#57).
- Daily accuracy report built from real history, encrypted to the owner, with the pre-registered method-switch verdict (#54, #56).
- Last live price per day kept encrypted in carried state (#52).
- Offline studies of range coverage by volatility state, a non-default volatility variant and a permutation test (#49, #53).
- Optional second news source list from a repository secret (#63).

### Changed
- News keeps the 40 most relevant items of the last 48 hours instead of the 40 newest; still published newest first. Summaries run in parallel, numbers are compared in normalised form, and failed stories are not retried for 6 hours. Wider keyword list (#63).
- Brief: forecast cards start with the dollar, news cards are the most relevant items, and a short sentence marks a record close or a sharp weekly move of the dollar (#63).
- The Cloudflare scheduler is the only trigger of the publish workflow. No idle runs, no run-to-run chaining, no GitHub watchdog. The daily report runs from its own scheduled workflow (#62).
- The news step's log lines are visible in the run log (#62).
- The lead parser accepts numbers with thousands separators (#55).

### Fixed
- The forecast track log is encrypted at rest (#51).

### Removed
- Idle job, run chaining and the watchdog workflow (#62).
