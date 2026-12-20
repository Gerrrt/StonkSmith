# Retirement projection

`stonksmithdb retirement` answers one question: on the day you plan to retire,
what will the pension pay, what will the portfolio hold, and what do the two come
to together? It reads config, the cached DFAS pay tables and the workspace
databases. No login, no network, and it changes no balance or database.

```text
[*] BRS: 2% x 20.00 years x High-3 $9,096.89/mo
[+] Pension from 2032-06-01: $3,638.76/mo, $43,665.07/yr (gross, nominal)
[*] Left out of the portfolio: Schwab / 529 Plan
[+] Portfolio: $100,000.00 today, $201,495.68 by 2032-06-01 at 6%/yr
[+] Together: $51,724.90/yr, counting the portfolio at a 4% withdrawal (a rule of thumb)
[*] Assumes 3%/yr pay raises from the 2026 table; nominal dollars, before tax.
```

Every figure above is synthetic.

The whole report, with the Monte Carlo odds and a medical retirement set beside
the regular one, as `stonksmith-demo` prints it for its invented household:

![stonksmithdb retirement, run against the demo's invented household](images/retirement-demo.png)

## Setting it up

1. Set `[TSP] fund`, `rank`, `basd`, `member_contribution` and
   `agency_contribution`. Use 0 for a percentage you do not contribute. The TSP
   broker will not fetch a pay page without all five.
2. Run `stonksmith tsp -M tsp` once. That caches the DFAS basic pay page for
   your grade family in `~/.stonksmith`, and the projection reads only that
   cache.
3. Set `[RETIREMENT] retire_on`, plus any promotions you expect:

   ```ini
   [RETIREMENT]
   retire_on = 2032-06-01
   plan = brs
   promotions =
       W3 | 2027-06-01
       W4 | 2031-06-01
   ```

Each key is described in the shipped `stonksmith.conf`. `plan` is `brs` (the
default) or `high3`. `raise_percent`, `return_percent` and `monthly_contribution`
default to 3, 6 and 0. `raise_percent` cannot be negative: the model takes the
last 36 months as the highest, which only holds while pay does not fall.

## The pension

The benefit is the statutory formula: **multiplier × years of service × High-3**.

- **Multiplier.** 2.0% per year under the Blended Retirement System and 2.5% under
  legacy High-3.
- **Years of service.** Whole months from BASD to `retire_on`, divided by 12. If
  that is under 20 years there is no regular retirement, and the command fails
  instead of printing a pension that would never be paid.
- **High-3.** The average of the 36 months before the retirement month. Each
  month is priced at the grade you will hold and the service band you will be in
  on the first of that month.

When the window reaches back before today, those past months are priced at
today's grade unless `promotions` says otherwise, and the output warns about
it. To correct it, list the grade you held then with its date of rank, even
though it is in the past:

```ini
promotions =
    W2 | 2022-06-01
    W3 | 2026-06-01
```

A grade change that lowers basic pay, such as a W-4 commissioning as O-1E,
fails the command. High-3 is taken as the final 36 months, which is only the
highest 36 while pay never falls.

The month-by-month pricing is the part a quick estimate gets wrong. A promotion
18 months before retirement raises only the last 18 months of the window. If you
price the whole pension at the final grade, you overstate it by the difference
on every earlier month, and that error lasts for life.

Future pay is the cached table's rate grown by `raise_percent` for each year
after that table took effect. Each grade family keeps its own table year, so a
newer warrant officer page is not given raises it already contains. A cached page
that parses to no rates, whose columns do not line up, or that states no
effective date is refused, with the command that caches a fresh one. DFAS publishes only the current year, so this is an
assumption, and the output says so. A month the table has no rate for is left
out of the average and named. It is never averaged in as zero.

## The portfolio

The starting total is the newest balance of every account in the workspace, with
two exceptions:

- **Accounts with a beneficiary are left out automatically.** A 529 is a child's
  school money, not retirement money.
- **Accounts listed in `[RETIREMENT] exclude_accounts` are left out.** Use this
  for accounts the data cannot tell apart, such as a child's Trump Account kept
  under `[MANUAL]`. Use the `Source / Account` label a run prints. A listed name
  that matches nothing is flagged, so a renamed account does not quietly slip
  back in.

The total grows at `return_percent` a year, compounded monthly, over every
calendar month from the current one to the month before retirement. The current
month is counted whole, which credits a few days of growth the money has not
had yet. Each month adds
`[TSP] member_contribution` plus `agency_contribution` as a percentage of
projected basic pay for the month being worked, plus `monthly_contribution`,
posting on `[TSP] contribution_day` (the last day of the month when unset).
`monthly_contribution = measured` takes that figure from the saving Monarch's
cash flow shows instead; see
[*With the retirement projection*](cashflow.md#with-the-retirement-projection). A
posting on or before today is already in the balance, as the TSP accrual
counts it, so it is not added again. That only holds when the TSP units
reach the latest posting. Coverage is read from the holdings' units-as-of dates,
not the price date, and a count that stops short, or has no date at all, fails
the command with the TSP run that brings it current. A
contribution percentage that does not parse fails the command rather than
counting as zero, and months with no published rate are named.

The command fails rather than guess when the total would be wrong: a database
that will not open, an account with no balance recorded, or an account in a
currency other than dollars. List an account you mean to leave out in
`exclude_accounts`. A `retire_on` that is not in the future also fails.

## A medical retirement

Set `disability_percent` to project a disability retirement under chapter 61
beside the regular one. It is off until you do.

```ini
[RETIREMENT]
retire_on = 2032-06-01
plan = high3
disability_percent = 40
medical_retire_on = 2029-06-01
```

```text
[*] Medical retirement on 2029-06-01, 40% DoD rating: greater of 2.5% x 21.00 years (52.50%) or the rating capped at 75%. 52.50% of High-3 $8,402.11/mo, set by service.
[+] Medical pension from 2029-06-01: $4,411.11/mo, $52,933.32/yr (gross, nominal, before any VA offset)
[+] Medical: portfolio $180,214.55 by 2029-06-01; together $60,141.90/yr at a 4% withdrawal
[*] Medical against regular: $9,812.40/yr less pension, starting 36 months earlier.
[*] By 2032-06-01 the medical path has drawn $158,799.96 of pension, and its portfolio is $214,640.50 with nothing paid in after 2029-06-01.
```

Every figure above is synthetic.

The benefit is 10 U.S.C. 1401, Formula No. 1: **the greater of the plan's
multiplier × years of service, or the DoD disability rating capped at 75%, ×
High-3.** Only the rating is capped. The service alternative is not: the column
that once held the whole benefit to 75% was struck by Pub. L. 111-383, so a
career past 30 years can earn more on service than any rating.

- **The multiplier is the plan's.** 2.5% under legacy High-3 and 2.0% under BRS.
  Older material often says 2.5% for every disability retirement, but the 2016
  NDAA (Pub. L. 114-92) changed column 2 of the formula to the multiplier
  section 1409 sets, which is 2.0% for a BRS member.
- **High-3 is priced for the medical date.** It is the same month-by-month
  average as the regular pension, over the 36 months before
  `medical_retire_on`. Retiring earlier usually means fewer months at a
  higher grade.
- **The rating is the DoD one**, from the medical board, not the VA's. The two
  are often different numbers.
- **`tdrl = yes`** puts the start on the temporary disability retired list,
  which pays at least 50% while on it. The list lasts up to three years, and
  this does not model the rating it ends on.
- **Under 30% with under 20 years is severance, not retirement.** The command
  fails and says so instead of printing a pension. Severance pay is not
  projected.

`medical_retire_on` defaults to `retire_on`, which compares the two on the same
day. When the medical date is earlier, the last line carries that path to the
regular date. It adds the pension drawn in the meantime, with no cost-of-living
adjustment, and grows the portfolio with nothing more paid in. That is the
comparison the choice turns on: a smaller pension that starts sooner against a
larger one that starts later.

What it leaves out matters more here than for the regular pension:

- **VA compensation.** It is tax-free, and with under 20 years of service it
  offsets retired pay dollar for dollar unless Combat-Related Special
  Compensation applies. So the real monthly total is close to whichever of the
  two is larger, not their sum.
  At 20 years or more with a VA rating of 50% or higher, concurrent receipt
  changes that. None of this is modelled. The pension line says "before any VA
  offset" so the gap is visible.
- **Tax.** Disability retired pay is taxable for most members who joined after
  September 1975, unless the disability is combat-related. The output is before
  tax, like the rest of it.
- **A second career.** A medical retirement usually starts one sooner.

## The odds

Set `target_income` to ask how likely the plan is to work, not just where the
average year lands. It is off until you do.

```ini
[RETIREMENT]
retire_on = 2032-06-01
target_income = 60000
```

```text
[*] Monte Carlo, 5,000 paths at 6%/yr with 15% volatility: a $60,000.00/yr target from 2032-06-01; the pension covers $43,665.07 of it, so the portfolio funds $16,334.93/yr, rising 2.5%/yr for 30 years.
[+] Odds the target lasts 30 years: 10.5% (within 0.9 points from sampling)
[*] Portfolio on 2032-06-01: $131,537.35 at the 10th percentile, $191,196.65 median, $282,397.68 at the 90th.
[!] Where it falls short, the portfolio runs out after 12.7 years at the median, and the pension is all that is left.
```

Every figure above is synthetic. A gap of $16,000 a year is about 8% of that
portfolio, well past the 4% rule of thumb, which is why the odds are low.

`target_income` is yearly spending in dollars as of `retire_on`, the same
dollars the pension line prints. The simulation does three things:

- **The pension is the floor.** It is paid whatever markets do, so it comes off
  the target first and only the rest, the gap, is drawn from the portfolio. A
  pension that covers the whole target prints that the target holds whatever
  the markets do, and runs nothing.
- **Up to `retire_on`, each path replays the projection's own deposits** under a
  random monthly return. Returns are lognormal with the mean set so the
  *average* path lands on the projected balance above it. Without that
  correction the mean path runs ahead of your stated return, and the odds come
  out better than your inputs. With `volatility_percent = 0` every path is the
  projection exactly.
- **After `retire_on`, each path pays the gap monthly**, raised by
  `inflation_percent` once a year, for `years_in_retirement` years. The pension
  rises with prices through its cost-of-living adjustment, so the gap above it
  does too. A path fails the first month its balance goes below zero.

The percentage is the share of paths that never fail. The margin beside it is
sampling error only. It says how much another seed would move the number, not
whether 6% and 15% are right, which matters much more. The seed is fixed, so
the same inputs give the same odds on every run, and a change in the number
means a change in the inputs.

| Option | Default | Meaning |
| --- | --- | --- |
| `target_income` | off | Yearly spending to fund, in `retire_on` dollars |
| `volatility_percent` | 15 | Standard deviation of the yearly return. Near 10 suits a 60/40 mix |
| `inflation_percent` | 2.5 | Yearly rise in the gap after retirement |
| `years_in_retirement` | 30 | How long the portfolio has to fund the gap, counted from `retire_on`. A medical run ends on the same date |
| `simulations` | 5000 | Paths to run, 100 to 100,000 |

### Odds for a medical retirement

With both `disability_percent` and `target_income` set, the medical retirement
gets odds of its own, printed after its pension and set against the regular
ones:

```text
[*] Medical odds run to the regular plan's end, 2060-06, on the same target: $70,000.00/yr in 2030-06-01 dollars is $66,627.01/yr in 2028-06-01 dollars at 2.5% inflation.
[*] Medical: Monte Carlo, 1,000 paths at 6%/yr with 15% volatility: a $66,627.01/yr target from 2028-06-01; the medical pension covers $45,810.63 of it, so the portfolio funds $20,816.37/yr, rising 2.5%/yr for 32 years.
[+] Medical: odds the target lasts 32 years: 1.1% (within 0.6 points from sampling)
[*] Medical: portfolio on 2028-06-01: $142,825.23 at the 10th percentile, $175,155.73 median, $220,802.80 at the 90th.
[!] Medical: where it falls short, the portfolio runs out after 9.3 years at the median, and the medical pension is all that is left.
[*] Odds against regular: 1.1% medical, 39.6% regular, the same markets month for month.
```

Every figure above is synthetic. Three things are held fixed, so the two
percentages differ only because the plans do:

- **The same end.** The medical run lasts until the regular plan's end,
  `retire_on` plus `years_in_retirement`, not for `years_in_retirement` from its
  own date. A retirement two years sooner funds two more years. That is the
  real cost of starting early, and giving each plan the same 30 years would
  hide it.
- **The same target.** `target_income` is in `retire_on` dollars. The medical
  run restates it in the medical date's dollars at `inflation_percent`, and then
  raises it each year the same way, so both plans ask for the same spending in
  the same year.
- **The same markets.** Every path draws one return per calendar month from
  today, from its own fixed seed, whether that month falls before or after a
  retirement. Month 30 of path 812 has the same return in both runs. A medical
  retirement identical to the regular one prints identical odds, and a test
  holds it to that.

The medical pension is the floor, the same way the regular one is. Two limits
from the section above carry over and matter more here:

- **It is gross retired pay, before any VA offset.** VA compensation that
  replaces part of it is tax-free and also paid whatever markets do, so the
  real floor is usually at least as high. It is not modelled.
- **A TDRL start is held at its TDRL figure for the whole run.** The list ends
  within three years on a final rating this does not know, so with `tdrl = yes`
  the odds assume the TDRL pay never changes.

A rating under 30% short of twenty years is severance, which has no pension to
stand on, so it gets no odds.

Returns here are independent from month to month. Real markets have runs of
bad years, and the order of returns early in retirement matters most. A
history-based bootstrap would catch more of that, and this does not do one.
Treat the number as a way to compare plans, such as a later date or a smaller
target, not as a forecast.

## What it is not

The output is in nominal dollars, before tax. It does not model VA disability
offsets, SBP premiums, the BRS lump-sum option, reserve service, or a second
career's income. The combined line converts the portfolio to income with a 4%
withdrawal rate, and labels that a rule of thumb because it is one. Use the
output to argue with your own inputs, not as a statement of what DFAS will pay.
