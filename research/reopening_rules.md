# Where do coins reopen after closed days: rules

**Withdrawn on 24 December 2026.** No check and no score was run. A live test with prices from the evening and the night (branch `feat/morning-live-test`) takes its place.

Written before any tether value of these days was paired with any coin or dollar price. The counts, the check of the inputs, the power estimate and the outcome go into the pull request.

**Question.** The coin market rests on Fridays and holidays; tether trades on. Does tether's move over the closed days forecast the next close of the five gold coins better than "no change"?

**Where the idea comes from, said plainly.** In #223 the same rule failed over all days. Its 26 days after a closure looked good, but that was one of 13 side readings, so it counts for nothing. Here that one reading is tested once, on days that no study has ever paired with tether: 24 October 2020 to 19 October 2025, the last day before #223 begins.

**Data.** Coins and the dollar: the daily closes of our own published history, one fixed snapshot. Tether: the daily values in our own saved files; the value of a date is the one in the earliest saved version that holds it. Nothing else enters a forecast.

**Days.** An open day is as in #217: not a Friday, and at least one coin's price differs from its last one. R is an open day whose previous open day L lies two or more days back. The dates between them are the closed days.

**Forecast for R.** Last price before R x exp(0.5 x s), against the last price itself.
- s = log move of tether from the value of L to the value of the last closed day, the day before R. Both values must exist for exactly these dates; nothing is filled in.
- 0.5 was fixed in #221, before any score. Nothing is fitted.
- A coin that changed on a closed day starts from that price and that date.
- Which values stand for "the evening of L" and "the night before R" depends on the clock time behind a daily value. Check 1 settles it, and only it. If a daily value turns out to be the first of its date and not the last, s runs from the value of L + 1 day to the value of R.
- A coin whose own move, or whose s, is beyond 25% is left out that day for both methods.

**Checks that stop the study before any score.** The limits are fixed here, before the first look. None of them uses a coin or dollar price next to a tether price.
1. Clock time. Our files hold bitcoin in toman under the same dates. Bitcoin in toman divided by tether in toman is bitcoin in dollars, and its hourly world price is public. For every hour from the start of the date to 36 hours later: the median distance between the two. The hour with the smallest distance is the clock time of the daily value. It must be at or before 05:00 on the next day, for all dates together, for each year with 100 or more dates, and for Fridays alone. At that hour the median distance must be at most 0.5%, and at 09:00 on the next day at least 1.5 times as large.
2. Overlap. From October 2025 our files also hold tether with real clock times. On at least 90% of the dates the daily value must lie within 0.5% of the last recorded point at or before the clock time found in check 1.
3. Coin dates. Our saved files hold their own daily values of the coins. In every year, the closes used here must be closer to the saved value of the same date than to that of the day before or after.
4. Enough days: at least 120 usable reopenings, and s different from zero on at least 80% of them.

**Score.** Error |ln(forecast / close)|, the coins of a day averaged into one number. Gain = 1 - (sum of forecast errors) / (sum of no-change errors). Bootstrap over blocks of 4 calendar weeks, 10,000 draws, fixed seed.

**Pass, all four**
1. The 99.4% interval of the gain is above zero. This is the eighth study on these coin weeks, so the usual 5% is shared by eight.
2. Tether must add something to the general rise of prices: against "last price x the average move of all earlier reopenings", the 95% interval of the gain is above zero. The average uses at least 20 earlier reopenings; before that it is "no change".
3. The gain does not depend on how open days are read: with a weekday counted as open when any coin or any currency changed, the 95% interval of the gain is above zero.
4. The gain is above zero in the first half of the reopenings and in the second half.

**A second question, judged on its own.** The same rule for the dollar, with marks 1, 2 and 4. It cannot rescue the first question.

**One run.** No tuning. The same command is rerun only if no score was produced. The job refuses to score when an earlier result exists, when it cannot tell, or when the number of usable reopenings is not the one that was counted.

**Readings that decide nothing.** Each coin; each year; one closed Friday and longer closures; 0.5 replaced by 1; 18K gold; tether's move of the closure before, which should show nothing; the score without dips, as in #223; all next days together, with "no change" on ordinary days.

**What a pass would show:** after closed days this fixed rule beat "no change" on five years of past closes. **What it would not show:** anything about ordinary days, where the forecast stays "no change", about direction in general, or that it holds live. Two years in the middle have missing dates. The live record decides whether it lasts.
