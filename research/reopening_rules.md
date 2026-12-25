# Where do coins reopen after closed days: rules

Written before any tether value of these days was paired with any coin or dollar price. A first version was committed and then withdrawn unused, before any check or score. The points marked (changed) differ from it. All were fixed before anything was counted, except two that are named as later. Most can only stop the study or make a pass harder. Some can move a check or a gain either way. None was chosen after seeing checks 1 to 3 or a score.

**Why there is a second run.** The first run (#266) stopped at check 1, before any score. The cause was then looked for with tether and bitcoin alone. The dates are right, but on a typical day of 2024 bitcoin in toman stood about half a percent below the world price, with a gap that changed slowly from month to month. The check had measured a price level where it should have measured a date. The owner lifted the rule "no second try" once, for this run. The points marked (repaired) are the only differences from the first run. They were written after that stop and before any score. The results of all four checks are known by now, so they decide nothing new here. Only the score is unknown: no forecast error has been computed or seen by anyone.

**Question.** The coin market rests on Fridays and holidays; tether trades on. Does tether's move over the closed days forecast the next close of the five gold coins better than "no change"?

**Where the idea comes from, said plainly.** In #223 the same rule failed over all days. Its 26 days after a closure looked good, but that was one of 13 side readings, so it counts for nothing. Here that one reading is tested once, on days that no study has ever paired with tether: 24 October 2020 to 19 October 2025, the last day before #223 begins.

**Data.** Coins: the daily closes of our own published history, in one fixed snapshot named in `reopening.py`. Tether: the daily values in our own saved files. The value of a date is the one in the earliest saved version that holds it. (changed) In each saved version only the evenly spaced dates are read, and only dates that were over when the version was saved. Nothing else enters a forecast.

**Days.** An open day is as in #217: not a Friday, and at least one coin's price differs from its last one. R is an open day whose previous open day L lies two or more days back. The dates between them are the closed days. (changed) If a date between them that is not a Friday has no close of any coin, nobody can tell whether it was closed, and R is left out.

**Forecast for R.** Last price before R x exp(0.5 x s), against the last price itself.
- s = log move of tether from the value of L to the value of the day before R. Both values must exist for exactly these dates; nothing is filled in. (changed) The first version allowed another pair of dates, had check 1 found another clock; that branch is gone.
- 0.5 was fixed in #221, before any score. Nothing is fitted.
- A coin that changed on a closed day starts from that price and that date. (changed) A coin without a close on L or on R is left out that day.
- A coin whose own move, or whose s, is beyond 25% is left out that day for both methods. (repaired) The own move is a log move, like s; the code did this from the start, only the sentence did not say it.

**Checks that stop the study before any score.** None of them uses a coin or dollar price next to a tether price. (changed) If one fails, the study ends. No limit is changed and no second try follows. (repaired) The owner lifted this once, see above. Whatever this run brings, there is no third.
1. Clock time. Our files hold bitcoin in toman under the same dates. Bitcoin in toman divided by tether in toman is bitcoin in dollars, and its world price is public. (changed) It is read every half hour, not every hour, because the full hours of local time lie between the full hours of the world price. This makes the check exact, and so easier to hold. (repaired) For every hour from the start of the date to 36 hours later: the signed log gap between the two, less the median gap of the 15 days before and the 15 days after. The day itself is not in that median, and a date with fewer than 10 of these days is left out. This takes out a steady price margin, which says nothing about dates. The distance is the median size of what is left. No other window was tried before this rule was written. A reviewer tried shorter and longer ones afterwards, still before any score, and the check holds with each of them. The hour with the smallest distance is the clock time of the daily value. (changed) It must lie between 18:00 on the date and 05:00 on the next day, for all dates together, for each year with 100 or more dates, and for Fridays alone. At that hour the median distance must be at most 0.5%, and at 09:00 on the next day at least 1.5 times as large.
2. Overlap. From 20 October 2025 our files also hold tether with real clock times. On at least 90% of the dates the daily value must lie within 0.5% of the last recorded point at or before the clock time found in check 1. (changed) That point may be at most 3 hours old, and at least 60 dates must be comparable.
3. Coin dates. Our saved files hold their own daily values of the coins. In every year from 2020 to 2025, the mean distance of the closes used here to the saved value of the same date must be smaller than to that of the day before and to that of the day after. (changed) The means are named here. Equal counts as not nearer. Only dates with all three distances count, and none beyond 25%. The number of such dates per year is printed before the run (added after the count, before checks 1 to 3), because a year without any would stop the study for no real reason.
4. Enough days: at least 120 usable reopenings, and s different from zero on at least 80% of them. A reopening is usable when at least one coin is.

**Score.** Error |ln(forecast / close)|, the coins of a day averaged into one number. Gain = 1 - (sum of forecast errors) / (sum of no-change errors). Bootstrap over blocks of 4 calendar weeks, Saturday to Friday, 10,000 draws, fixed seed, percentile interval. (changed) Weeks without a reopening stay in as empty weeks.

**Pass, all five**
1. (changed) The 99.5% interval of the gain is above zero. This is the tenth study on these coin weeks, so the usual 5% is shared by ten.
2. Tether must add something to the general rise of prices: against "last price x the average move of all earlier usable reopenings", the 95% interval of the gain is above zero. The average uses at least 20 earlier reopenings; before that it is "no change". (repaired) It is the mean of the log moves; the code did this from the start, only the sentence did not say it.
3. The gain does not depend on how open days are read: with a weekday counted as open when any coin or any currency changed, the 95% interval of the gain is above zero. (changed) Only currencies with a price of their own count, not those computed from others.
4. The gain is above zero in the first half of the reopenings and in the second half. (changed) With an odd number the middle one belongs to the second half.
5. (changed) Nobody knows in the morning whether a Saturday will be an open day. With every Saturday counted as open, whether or not a coin changed, the 95% interval of the gain is above zero.

**One run.** No tuning. The same command is rerun only if no score was produced. (repaired) The job refuses to run when an earlier result of the repaired study exists or when it cannot tell. It refuses to score when the number of usable reopenings is not the one written here: **245**, counted before any score.

**Readings that decide nothing.** Each coin; each year; without May to November 2023, where most tether dates are missing; one closed day and longer closures; 0.5 replaced by 1; the dollar. (repaired) Each gain once more without the calendar week that helped the forecast most, because mark 4 has no interval and one long closure with a large move could carry a half. If a half is above zero only with that week, a pass is reported as resting on one closure. (repaired) Check 3 by month and by coin, coins against coins; it is looked at before the run. (changed) The second question of the first version, about the dollar, is only a reading now, and the other readings of that version are dropped. 18K gold was dropped after the count, before checks 1 to 3 and any score, because the snapshot has no closes for it.

**What a pass would show:** after closed days this fixed rule beat "no change" on five years of past closes. **What it would not show:** anything about ordinary days, where the forecast stays "no change", about direction in general, or that it holds live. The live record decides whether it lasts.

**Outcome of the first run.** Stopped before any score. Check 1 did not hold for 2024: the clock is midnight, but the median distance is just above 0.5%. Checks 2 to 4 held.

**Outcome of the second run.** One completed run (51704426947), no rerun, nothing changed after seeing it. All four checks held and the forecast was scored. **Not passed:** marks 2 and 4 held, marks 1, 3 and 5 did not.
- On days when the coins did reopen, the forecast came closer than "no change", but not surely enough for the level fixed before the run.
- When open days are read in the other two ways, almost nothing of the gain is left. In the morning nobody knows whether a day will be an open one, so this is the number that would count in use.
- The gain comes from closures of one day. After longer closures there is none. No single week carries it.

There is no third run. The numbers are in the sealed result.
