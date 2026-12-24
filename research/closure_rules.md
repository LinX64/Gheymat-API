# A next-day range that knows how long the market was closed: rules

Written before any score exists. The counts, the power estimate and the outcome are in the pull request. This study computed no gain or coverage of the new rule on real prices before any of the three changes to these rules; real prices had given only counts of days, and the power estimate and the rehearsal used made-up prices on the real calendar.

**What this is, said plainly.** The range of #217 held the price about as often as it should on average, but too rarely on Saturdays. That gap was **seen on these same days**. So this is a **calibration fix, not new independent proof**. A pass says the fix repairs the known gap without proven harm on the days it was found on. The live record decides whether it holds.

**The rule, one form, no search**
- A closure of k days before the target day counts as extra nights: the range of #217 is widened, on both sides of the last close, by the factor sqrt(1 + c x k). k is the number of calendar days without trading between the last open day and the target day, Fridays and holidays alike. On ordinary days k = 0 and the factor is 1.
- **k is a condition, not a forecast.** The open days are read from the prices afterwards, as in #217. Fridays and announced holidays are known the evening before; a sudden closure, or a day on which prices did not move, is not. So the range means: if the market opens again after k closed days. A live version needs k from a calendar. That is why only the normal Friday closure decides below.
- **Why this form.** News and world prices keep moving while the market is closed. When moves of separate days are independent, their variances add up, so the variance grows in a straight line with the number of closed days and the width with its square root. c says how much one closed day adds compared with a normal night: 0 is nothing, 1 is a full night. One number for all codes and all lengths.
- **Past closures in the memory.** #217 learns from past moves, and moves over a closure sit among them. They are divided by the same factor before they enter the memory. Otherwise they would keep ordinary ranges too wide and be counted twice. So **ordinary ranges change too: they become a little narrower**.
- **Learning c.** For each earlier day after a closure and each code: r = the move divided by the end, on that side, of the range before widening. The widened range holds the move exactly when (r x r - 1) / k is at most c. So c is the 80% quantile of that number over earlier days after a closure in the same three-year lookback, each day with the same total weight, never below zero.
- **Shrinkage.** c is multiplied by n / (n + 20), with n the number of such days. With few closures seen, the rule stays close to #217. 20 is about four months of weekly closures.
- **Time.** Each day uses only closures whose outcome came before its basis day ended. A move enters the memory with the factor known at that time and is never restated.
- Everything else (memory, lookback, at least 260 earlier moves, open days, repeated prices, wrong units) is #217 without change. With c = 0 the rule is #217 exactly; a test checks this.

**Measure.** One market day, all codes of that day averaged. Range score and coverage as in #217. Gain = 1 - (score of this rule) / (score of #217) on the same days and codes. Bootstrap over blocks of 4 weeks, 20,000 draws, fixed seed. The last 52 weeks are the same as in #217.

**What decides.** Conditions 1 and 4 are decided on Saturdays after one closed Friday. Condition 3 uses those and ordinary days. Other closures are a reading. The rule still learns c from every earlier closure, since their length is known by then.

**Pass, all of**
1. Coverage on days after a closure between 75% and 85%, before the last 52 weeks and in them.
2. Coverage on ordinary days between 78% and 82% before the last 52 weeks.
3. Over the deciding days, the 95% interval of the gain is not entirely below zero.
4. On days after a closure, the 99% interval of the gain is above zero before the last 52 weeks.
5. Coverage on ordinary days between 75% and 85% in the last 52 weeks.

**How much one mark says.** With 42 Saturdays in the last 52 weeks, a right rule at exactly 80% misses 75% to 85% about 30% to 42% of the time (standard error 0.05 to 0.06). A failure of that mark alone still fails the study, but it is weak evidence against the rule.

**One run.** No tuning. The same command is rerun only if no score was produced. The job refuses to score when a kept result of an earlier run exists, when it cannot tell, when there is no valid key to seal the owner's copy with, or when the input or the number of deciding Saturdays (493 before the last 52 weeks, 42 in them) is not the one that was counted.

**Readings that decide nothing.** All Saturdays; closures other than one normal Friday; closures of two days or more; coins; currencies; the learned c.

**A pass would not show** anything about direction, about single codes, about the weekly range, or that long holidays are right: they are few, and one number has to serve all lengths.
