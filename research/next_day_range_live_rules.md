# Price range for the next trading day: the live test

Written and pushed on 24 December 2026, before the first counted day. The rules and looks stay as they are.

## What is tested

- The range the feed publishes from release 3.0.0 on: 80%, for the close of the next trading day, for every currency and coin with enough history. The method passed on past data on 24 December 2026.
- It is compared with a range of fixed width: the 80% point of the past daily moves over the same three years.
- It says nothing about direction. There is no middle price.

## The record

- Every night a job seals the ranges for the next trading day, after the last prices and before the next opening, and prints the hash of the sealed file. Only the first file of a day counts.
- A night without a file cannot be filled in later. Every run says how many trading days have no file.

## Which days count

- A day counts when it is a trading day and the calendar day before it was one too. That leaves out Saturdays and days after a holiday, as in the feed, because the range is weaker there. This was decided from past data, before the first live day.
- The first possible day is Sunday 27 December 2026. There are at most five a week.

## The two looks

- After exactly 24 and exactly 100 counted days, each over all of them from the first one.
- A look passes when both hold:
  1. the real price is inside the range on 75% to 85% of the days, as the average over days of the share of codes inside;
  2. the average interval score is better than that of the fixed width.
- **It passes live at the first look that passes.** If neither does, the live condition is not met. There is no other look, and no result between looks is used for anything.

## What it can tell

- Codes move together, so a day is close to one observation. A perfect 80% range then lands between 75% and 85% in about 55 of 100 tries at 24 days, and in about 80 of 100 at 100 days. A range that really holds only 70% also passes the first part in about 35 of 100 tries at 24 days.
- So the first look can only find a clear fault. The proof is the test on past data.

## Running it

- Scores are sealed for the owner. The public log says only that a file was sealed.
- Only the plumbing may be repaired. Each repair is its own commit.
- The test ends on 30 September 2027. A look not reached by then counts as not passed.
