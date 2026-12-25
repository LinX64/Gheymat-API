# Five gold coins from 08:00 to noon: the second live test

Written and pushed before the first scored day, 26 December 2026. Nothing ships from this branch. After the tag `noon-test-1` the rules, the weight and the looks stay as they are. The first live test (tag `morning-test-1`, rules in `live_morning_rules.md`) is not changed by anything here.

## What is new

Only the target. The forecast, the prices, the open days, the looks and the interval are those of the five coins in the first test, and the code calls the same functions. The first test scores that forecast against the coin's price at 20:45. This one scores it against the price at 12:00.

Why noon: the night's news reaches coin prices in the morning, and by noon less of the day's own movement has been added to it.

## The test

All times are Tehran time.

- Made at 08:00 on day R for each coin: price at 08:00 x exp(0.2 x signal). The signal is half the sum of the moves of 18K gold, world gold and tether, as logs, from the hour when the coin's price first appeared to 08:00.
- Compared with "no change", which is the coin's price at 08:00. Target: the coin's price at 12:00 on day R.
- The price at a time is the newest recorded one at or before it, at most 3 hours old. The record keeps an hourly price while a coin rests. So a coin that has not moved by noon counts with a move of zero, and the forecast loses on it.
- A day is open by the rule of the first test: it is not a Friday, and at least one coin at 20:45 differs from its price at 08:00. A day whose first change comes after noon is therefore open and counts.
- A coin is left out for a day when the first test could not make its forecast, when it has no price at 12:00, or when its move from 08:00 to 12:00 is above 25%. A missing price at 20:45 does not leave it out here.
- The error of a day is the average over its coins, for the forecast and for "no change", as logs. Gain = 1 - (sum of the forecast's errors) / (sum of the no-change errors).
- Looks after exactly 60, 120 and 240 open days that could be scored, each over all days from the first one.
- **It passes at the first look whose 99% interval of the gain is above zero.** The interval uses blocks of 5 open days and the t distribution.
- If no look passes, the idea is dropped.

## A second try on the same days

- Both tests use the same days and the same forecast. It was decided on 25 December 2026, before any live day was scored, that a pass of either test counts as a pass for coins.
- Two tries have more luck than one. By its own rules the first test passes in about 3 of 100 cases without any effect, and in about 6 of 100 when the forecast gains nothing. For "at least one of the two passes" the upper bound used here is twice that: about 6 and 12 of 100. Whoever reports a pass of either test reports this bound with it.
- Noon had been looked at before. On 24 December 2026, while the first test was being designed, several other forms, made at 09:00, were compared with noon prices on the learning days (20 October 2025 to 4 July 2026). Most of them gained more at noon than in the evening. The signal, the weight and the looks used here are those already frozen for the evening. Nothing was tuned for noon.

## What to expect

In made-up markets this test passes about as often as the first one. Less movement of the day's own helps it, and coins that have not moved by noon cost it. With a real effect, the chance that at least one of the two passes is 1 to 12 points higher than for the first test alone at 60 days, and 2 to 16 points higher at 120 days. These markets match the table of the first test only roughly, so this is a guide and not part of the rules.

## What a pass means

- A forecast made at 08:00 is better than the coin's price at 08:00 at telling where the coin stands at noon on the same day.
- It speaks about open days only. Whether a day is open is known only in the evening, and on a closed day the forecast loses.
- It says nothing about the evening or the next day, and nothing about how large the gain is for a reader.

## Running it

- The job is the one of the first test with this study in its place. It prints how many days, looks and missing nights there are, never a score between looks. The result is sealed for the owner. The first result of a look is final, and its sealed file is added to this branch.
- If a file cannot be read or a page of world gold prices comes back empty, the job stops instead of scoring fewer days.
- After the tag only the plumbing may be repaired, for example a download or a library that no longer installs. Each repair is its own commit and is named with the outcome.
- The test ends on 31 March 2028. A look that is not reached by then counts as not passed.
