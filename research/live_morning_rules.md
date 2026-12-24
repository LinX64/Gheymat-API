# Morning forecast for 18K gold and five gold coins: the live test

Written and pushed before the first scored day, 26 December 2026. Nothing ships from this branch. After the tag `morning-test-1` the rules, weights and looks stay as they are.

## Why live

- 18K gold: this forecast passed its test on past data on 24 December 2026 (branch `feat/gold-night-study`). It still has to beat "no change" live.
- Coins: the forecast needs prices from the evening and the night. Hourly prices exist for 20 October 2025 to 4 July 2026, and the forecast was built on them. Earlier years hold only one price a day, so only new days can test it.

## Prices

- The hourly prices that the nightly sealed record keeps for every code. They come from one source with one clock. The sell price counts, or the buy price where there is no sell price. If two records differ for the same time, the earlier record counts.
- World gold is measured by a gold-backed token that trades all day and all week, once an hour. Its hours end at half past, Tehran time, so its price at 08:00 is the one from 07:30.
- The price at a time is the newest one at or before it, at most 3 hours old. A move above 25%, taken as a log, is a wrong price or a wrong unit.
- A missing price or a wrong one leaves out what needs it for that day. For a coin's own price that is one coin. For 18K gold, tether or world gold it is all five coins.

## Open days

All times are Tehran time. A day is open when it is not a Friday and the price of at least one coin at 20:45 differs from its price at 08:00. It counts once the record reaches its end. The first possible day is 26 December 2026. A night without a record loses its prices for good; nothing is filled in later, and every run prints how many nights are missing since the first one, 24 December 2026.

- Whether a day is open is known only in the evening, so a pass speaks about open days only. On the learning days the gain of the coins over all days was about a third smaller than over open days.
- A look counts the open days that could be scored, so gold and coins can reach their looks on different dates.

## 18K gold

- Made at 08:00 on day R: last price of the day before x exp(0.3 x move of world gold from 22:00 to 08:00).
- Compared with "no change", which is the last price of the day before. Target: the last price of day R.
- Gain = 1 - (sum of the forecast's absolute errors) / (sum of the no-change absolute errors), errors as logs.
- **It passes when the gain over the first 24 open days is above zero.**
- If not, the live condition is not met and gold is not shown. After 72 open days the gain over all 72 is reported as well, whatever the first look said. It changes neither a pass nor a fail. There is no other look.
- What 24 days can tell, from made-up markets built on the learning days: if the gain seen on past data is real, about 7 of 10 tries pass. Without any effect about 4 of 10 pass. Over 72 days it is about 8 and 3 of 10. So this check can only find a clear fault in live use; the proof is the test on past data.

## Five gold coins

- Made at 08:00 on day R for each coin. Start: the coin's price at 08:00, and the hour when that price first appeared. If a night is missing from the record, that hour is the first recorded one with the price. A coin that has rested for more than 5 days, or that shows no other price before it in the record, is left out for the day.
- Signal: half the sum of three moves from that hour to 08:00, as logs: 18K gold, world gold and tether. A coin's value can be followed through 18K gold, or through world gold and tether together. The signal is the average of the two.
- Forecast = start x exp(0.2 x signal). Target: the coin's price at 20:45 on day R.
- The error of a day is the average over its coins, for the forecast and for "no change". Gain as above.
- Looks after exactly 60, 120 and 240 open days, each over all days from the first one.
- **It passes at the first look whose 99% interval of the gain is above zero.** The interval uses blocks of 5 open days and the t distribution.
- If no look passes, the idea is dropped.

Chance to pass by each look, from made-up markets built on the learning days:

| True effect | 60 days | 120 days | 240 days |
|---|---|---|---|
| None | 2% | 3% | 3% |
| So small that the forecast gains nothing | 3% | 5% | 6% |
| Half of what the learning days show | 8% | 17% | 33% |
| Three quarters | 20% | 52% | 91% |
| All of it | 46% | 92% | 100% |

- Effects usually shrink on new days, so the first look is more likely to stay open than to pass.
- The last row takes its effect from the same days the forecast was built on, so it is optimistic.
- A 99% interval does not mean a 1% chance of a wrong pass. With three looks about 3 of 100 pass without any effect, and about 6 of 100 when the forecast gains nothing.

## Where the choices come from

- Weights, hours and the form of the signal come only from 20 October 2025 to 4 July 2026. Several forms, and weights from 0.1 to 0.8, were tried there. The low weight was taken because it is the easiest to prove, not because it gained the most.
- 12 November to 23 December 2026 is not scored. Earlier tests had already compared coins with world gold or tether on those days.

## What a pass means

- Coins: a forecast made at 08:00 for the same evening is better than the coin's price at 08:00.
- 18K gold: a forecast made at 08:00 for the last price of the same day is better than the last price of the day before.
- Neither is a forecast made the day before, and a pass says nothing about how large the gain is for a reader.

## Running it

- The job prints how many days, looks and missing nights there are, never a score between looks. Results are sealed for the owner. The first result of a look is final, and its sealed file is added to this branch.
- If a file cannot be read or a page of world gold prices comes back empty, the job stops instead of scoring fewer days.
- After the tag only the plumbing may be repaired, for example a download or a library that no longer installs. Each repair is its own commit and is named with the outcome.
- The test ends on 31 March 2028. A look that is not reached by then counts as not passed.
