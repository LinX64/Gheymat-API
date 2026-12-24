# Next open day on recorded prices: rules

Written before any score exists. The counts, the power estimate and the outcome are in the pull request.

**What this is.** A second attempt at an idea whose first study stopped before any score. These data were chosen after that study's check of the closes failed. No outcome had been seen when these rules were written, and no relation between tether moves and coin moves had been computed, not even a correlation. An independent reader checked a first version of these rules; the points marked (changed) follow from that check, also before any score.

**Data.** Our own prices recorded at the time: from 20 October 2025 to July 2026, and the prices our API published from November to 23 December 2026. No other source is read. (changed) From 12 November, tether and coins may come from different sources.

**Forecast.** Close on the last open day L x exp(0.5 x s), against "no change". Nothing is fitted; 0.5 was fixed in the live record (#221) with its reason.
- s = log move of tether from the start point to the end point.
- Start point: the tether point nearest 20:30 on L, at most 3 hours away.
- (changed) End point: last tether point stamped and first recorded by us at or before 09:00, at most 3 hours old. Stamp-only is a reading.
- (changed) The same recorded-by test applies to the start point and to the last coin close. "First recorded" is the time of the first saved version that holds the point. For the published prices it is the time of the last publication at or before 09:00 that day, read as it stood then.
- (changed) This is the rule of the live record with a stricter end point, not exactly the same rule: the live record reads its source after 09:00 and tests the stamp only.
- A coin's close is its last recorded price of the local date, at 20:00 or later. A coin that changed on a closed day starts from that price and that day's 20:30.

**Days.** R is not a Friday and at least one coin's close differs from its close before. L is the open day before it. Every date from L to the day before R needs a close. (changed) Whether R was open is known only from its close; condition 2 covers this. Everything else below is decided by what was recorded by 09:00.
- A coin whose price at 09:00 is no longer its last close is left out that day.
- A day is left out when tether showed a single price during the 8 hours before the start point: a source that stood still and caught up overnight would look like skill.
- (changed) The 25% limit applies to tether's and the coin's move. Beyond it the coin is left out that day for both methods.

**Score.** Error |ln(forecast / close)|, the five coins averaged into one number per day. Gain = 1 - (sum of forecast errors) / (sum of no-change errors). Bootstrap over blocks of 2 calendar weeks, 10,000 draws, fixed seed. Fewer than 120 days: the study does not run.

**Pass, all three**
1. The 99.3% interval of the gain is above zero.
2. With weekdays on which no coin changed counted as open days, the 95% interval is above zero.
3. On days where both tether points are within 45 minutes of 20:30 and 09:00, the gain is above zero.

If only 2 or 3 fails, the result is "not robust", which is a fail. (changed) At exactly zero true gain, condition 1 is passed in about 1% of made-up samples, where the interval alone suggests 0.35%.

(changed) A pass is provisional; a gain at or below zero at #221's 24-day look withdraws it.

**One run.** (changed) Rerun the same command only if no score was produced. No tuning. The job itself refuses to score when a kept result of an earlier run exists or when it cannot tell. It also stops unscored unless it finds exactly the usable days of the recount: 141 open days and 23 weekdays without a coin change.

**Readings that decide nothing.** Each coin; days after a closure and ordinary days; the recorded and the published part; 0.5 replaced by 1; (changed) the stamp-only version; (changed) nights when no coin had changed for 3 hours before 20:30, scored apart from the others; (changed) the score without dips: a dip is an open day on which tether and the coins both fell, followed by a next usable open day on which both rose, and both days are left out. A short false drop in the source would look like skill on both.
