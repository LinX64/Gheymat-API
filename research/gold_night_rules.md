# Does 18K gold follow the night's world gold move?

Written and pushed before 18K gold was ever paired with world gold on the test days. One run, no tuning after it. Nothing ships from this branch.

An independent reader checked a first version of these rules and the code. The points marked (changed) follow from that check, before any score.

## What was tried before

(changed) A close relative of this idea failed. An earlier study (#212) moved the prices of five gold coins by the same world gold token's move from 20:30 to 03:30, over largely the same weeks. It gained 0.33%, with a 95% interval from -0.41% to 1.21%. Coins and 18K gold share much of their movement, so this is not a fresh idea on fresh weeks. New here: 18K gold itself was never tested on these days, and the night runs to 08:00. On the other days, a night that ended at 03:30 gave nothing for 18K gold either.

## Question

World gold keeps moving at night, while the local 18K gold price rests. If the last local price is shifted by a part of that night move, is it a better forecast of the day's last price than the last price alone?

## Forecast

- Made at 08:00 Tehran time on day R, before the local market moves.
- Start: the last saved price of 18K gold of day R-1, which is nearly always still the newest price at 08:00 (see the checks).
- Night move: the change of world gold (log) from 22:00 on day R-1 to 08:00 on day R. Only hourly prices whose hour had ended count, at most 3 hours old. World gold is measured by a gold-backed token that trades all day and all week.
- Forecast = start x exp(0.3 x night move).
- Compared with: no change, which is the start price itself.
- Target: the last saved price of 18K gold of day R.

The weight 0.3 and the hours 22:00 and 08:00 come from other days (20 October 2025 to 4 July 2026). There, weights of 0.3, 0.6 and 1 and starts from 20:00 to 24:00 were tried. The low weight was taken because it is the easiest to prove, not because it gave the largest gain.

## Days

- Every day from 12 November 2021, the first with hourly world prices, to 19 October 2025 that has a saved price for the day itself and for the day before.
- That makes exactly 1,410 scored days, counted from each series alone. (changed) If the run finds another number, it stops before it seals anything. The rehearsal on shuffled prices may count a few days more or fewer, because the four odd days move.
- Weekends, holidays and days without any change all count. No day is chosen by what the price did.
- One exception: a day move above 25% is left out for both methods. Four such days are known, all from 1 to 4 October 2023, when half the price was saved twice.

## Score

- Gain = 1 - (sum of the forecast's absolute errors) / (sum of the no-change absolute errors), errors as logs.
- Interval: circular block bootstrap, blocks of 14 days, 10,000 draws, fixed seed, percentiles.

## Pass

All three must hold:

1. (changed) The 99.5% interval of the gain is above zero over all test days.
2. The gain is above zero up to 31 October 2023 and also from 1 November 2023.
3. The gain is above zero in the last year, from 20 October 2024.

99.5% and not 95%, because this is about the ninth idea tested for this goal, on weeks that overlap.

(changed) The same code runs again only if no score was produced.

## What a result means

- (changed) A pass means exactly this: at 08:00, yesterday's last price moved by 0.3 of the night's world gold move beat yesterday's last price alone, as a forecast of the same day's last price. It is a morning forecast, not one made the evening before.
- (changed) The target is the price our source quotes. It also changed on about 95 of 100 Fridays in these years, when the market is closed, so it is not proof of trades at that price.
- A pass covers 18K gold only. Coins need their own proof.
- Before a pass is shown to users it still needs 24 live open days. Live days count from the push of this rule.
- A fail does not show that there is no effect, but the chance to miss a real one is small. With each series alone and made-up links between them: if half of the effect seen on the other days is real, all three rules hold in about 6 of 10 tries, and if all of it is real, nearly always. Without any effect the average gain is 1% below zero, because the shift then only adds noise, and none of 300 tries passed.

## Checks before the run

- Does the local price rest at night? On the other days the newest price at 08:00 equals the last price of the day before on 216 of 231 days, and the 15 differences are about 0.1%. Starting both methods from the 08:00 price instead gives nearly the same gain there. For 2021 to 2025 no prices within the day were saved, so there it is an assumption. (changed) If prices did move at night in those years, the start was already old at 08:00 and a pass would overstate the gain.
- Clock of the daily prices: bitcoin and tether from the same saved table, set against hourly world bitcoin prices, fit best at 23 to 25 hours after the start of the date in every year from 2020 to 2025. So a daily price is the last one of its date, and a forecast made at 08:00 cannot have seen it.
- The saved prices of 18K gold never changed between versions of the saved files.
- An error of the clock by some hours in the evening would only add noise.

## Readings that decide nothing

Weights 0.5, 0.66 and 1; each year; only days on which 18K gold changed; (changed) the night move without its average, to take out the general rise of gold; the 95% interval.
