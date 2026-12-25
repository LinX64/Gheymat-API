# Five gold coins from 08:00 to noon: the second live test

Written and pushed before the first scored day, 26 December 2026. Nothing ships from this branch. After the tag `noon-test-1` the rules, the weight and the looks stay as they are. The rules and the scoring of the first live test (tag `morning-test-1`, rules in `live_morning_rules.md`) are not changed by anything here. What changes is what its result means for coins: see "A second try on the same days".

## What is new

Only the target. The forecast, the prices, the open days, the looks and the interval are those of the five coins in the first test, and the code calls the same functions. The first test scores that forecast against the coin's price at 20:45. This one scores it against the price at 12:00.

Why noon: if the night's news reaches coin prices in the morning, then by noon less of the day's own movement has been added to it. An earlier look at other forms pointed partly the same way (see below), and noon was chosen knowing that.

## The test

All times are Tehran time. All moves and errors are logs.

- Made at 08:00 on day R for each coin: price at 08:00 x exp(0.2 x signal). The signal is half the sum of the moves of 18K gold, world gold and tether from the hour when the coin's price first appeared to 08:00.
- Compared with "no change", which is the coin's price at 08:00. Target: the coin's price at 12:00 on day R.
- The record keeps an hourly price while a coin rests. So a coin that has not moved by noon counts with a move of zero, and the forecast cannot win on it.
- A day is open by the rule of the first test: it is not a Friday, and at least one coin at 20:45 differs from its price at 08:00. A day whose first change comes after noon is therefore open and counts.
- The error of a day is the average over its coins of the absolute errors, for the forecast and for "no change". Gain = 1 - (sum of the forecast's errors) / (sum of the no-change errors).
- Looks after exactly 60, 120 and 240 open days on which at least one coin could be scored at noon, each over all days from the first one.
- **It passes at the first look whose 99% interval of the gain is above zero.** If no look passes, this test has not passed. The idea is dropped only if the first test does not pass either (see "A second try on the same days").

## Exact reading

- The price at a time is the newest recorded one at or before it. It may be up to 3 hours old, 3 hours included. This holds for world gold too, whose hours end at half past.
- The hour when a price first appeared is the first record of the unbroken run of equal prices that ends at 08:00. Missing hours and nights do not break a run.
- A coin is left out for a day when its price has rested for more than 120 hours at 08:00, when the record shows no other price before it, when a price it needs is missing, or when a move is above 0.25 up or down. The prices it needs are its own at 08:00 and 12:00, and those of 18K gold, world gold and tether at 08:00 and at the hour when its own price first appeared. The moves tested are those three and its own from 08:00 to 12:00, each by itself. A missing or wrong price at 20:45 does not leave it out.
- A coin that is left out can still open a day. A move above 0.25 does not open one.
- A day can be judged once the record reaches its end at 24:00.
- The interval uses blocks of 5 scored days in a row. F and N are the sums of the two errors in a block (forecast and "no change"), B is the number of blocks, and r is the sum of all F divided by the sum of all N. The standard error of the gain is sqrt(B / (B - 1) x sum of (F - r x N)^2) / (sum of all N). The interval is the gain plus and minus t times that error, with the two-sided 99% value of t for B - 1 degrees of freedom.

## A second try on the same days

- Both tests use the same forecast and the same open days. Each test counts its own days that could be scored. So a day can count for one and not for the other, and the two can reach a look on different dates. It was decided on 25 December 2026, before any live day was scored, that a pass of either test counts as a pass for coins.
- Two tries have more luck than one. The chance that at least one of the two passes is at most the sum of their two chances. By its own rules the first test passes in about 3 of 100 cases without any effect, and in about 6 of 100 when the forecast gains nothing. For this test the two chances were not worked out on the learning days. In made-up markets they were not above those of the first test. So the figure used here is twice the first test's: about 6 of 100 without any effect, and about 12 of 100 when the forecast gains nothing. It is an estimate, not a proven limit. Whoever reports a pass of either test reports this figure with it.
- Noon had been looked at before. On 24 December 2026, while the first test was being designed, several other forms, made at 09:00 with weights from 0.25 to 1, were compared with noon prices on the learning days (20 October 2025 to 4 July 2026). Of 22 combinations of form and weight, 13 gained more at noon than in the evening: 12 of the 13 that used tether, and 1 of the 9 that did not. The form used here was not among them. Its signal, weight and looks were fixed for the evening target later that day, with that look already known, and were frozen by the tag `morning-test-1`. Nothing was changed for noon afterwards. The choice of noon as a second target was made on 25 December 2026, knowing that look.

## What to expect

In made-up markets this test passes about as often as the first one when the forecast gains nothing, and no more often without any effect. Less movement of the day's own helps it, and coins that have not moved by noon cost it. On the learning days, depending on the coin, 78 to 95 of 100 first changes came before noon, so there is such a cost. With an effect of half to all of what the learning days show, and about 13 of 100 coin mornings still at noon, the chance that at least one of the two passes is 1 to 12 points of 100 higher than for the first test alone at 60 days, and 2 to 16 points higher at 120 days. With 30 of 100 or more mornings still, this test did not gain however strong the effect, and the chance is not higher at all. These markets match the table of the first test only roughly, so this is a guide and not part of the rules.

## What a pass means

- A forecast made at 08:00 is better than the coin's price at 08:00 at telling where the coin stands at noon on the same day. This is an average over the five coins, not a statement about each of them.
- It speaks about open days only. Whether a day is open is known only in the evening, not at 08:00 and not at noon. On a closed day that is not a Friday the forecast can win at noon only if a coin moved by noon and was back at its 08:00 price at 20:45. Over all days the gain is therefore expected to be smaller than the one tested here, by an amount that was not measured, and it can be below zero after a pass.
- A pass of this test alone is a pass for noon. It says nothing about the evening or the next day, and nothing about how large the gain is for a reader.

## Running it

- The job is the one of the first test with this study in its place. It prints how many days, looks and missing nights there are, never a score between looks. The result is sealed for the owner as `live-noon.bin`. The first result of a look is final, and its sealed file is added to this branch.
- If a file cannot be read or a page of world gold prices comes back empty, the job stops instead of scoring fewer days.
- After the tag only the plumbing may be repaired, for example a download or a library that no longer installs. Each repair is its own commit and is named with the outcome.
- The test ends on 31 March 2028. A look that is not reached by then counts as not passed.
