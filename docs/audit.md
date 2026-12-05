# The allocation and fee audit

```bash
uv run stonksmithdb audit
```

Every broker reports its own accounts, and every figure it gives is right. What none
of them can show is what only exists across all of them at once: the S&P 500 held as
FXAIX in a Roth, VOO in a brokerage and the C Fund in the TSP is three unrelated rows
to every source, and one market to the money. `audit` reads every database in the
workspace, as `stale` and `retirement` do, and reports three things.

It reaches no network, needs no login, and writes nothing, the config file included:
it is one of the `READ_ONLY_COMMANDS`.

## What it prints

From the demo's invented household (`uv run stonksmith-demo`):

```
[*] Mix: $165,995.64 invested in 5 funds across 4 accounts
    US Stock                    $124,934.24   75.3%  target 60%, +15.3 points <- outside the band
    International Stock          $22,562.40   13.6%  target 20%, -6.4 points <- outside the band
    Bond                         $18,499.00   11.1%  target 20%, -8.9 points <- outside the band
[*] Largest 5 funds
    VTI              $73,006.62   44.0%  in 2 accounts
    L 2050           $49,998.00   30.1%  in 1 account
    ...
[*] Overlap: 1 index held under more than one symbol
    US Stock Market: $74,936.24, 45.1% of what is invested, as VTI (0.03%), SPYM (0.02%)
      $22.29/yr in fees; $14.99/yr at SPYM's 0.02%
    VTI is held in: Joint Brokerage, 529 Plan
[*] Fees: $39.12/yr, 0.034% weighted, over 69.9% of what is invested
[+] 0 funds above 0.25% ([FEES] flag_above)
[-] No stated ratio, so not in the figure above: $49,998.00 in L 2050
```

**The mix** is the brief's allocation block over every account, against
`[ALLOCATION] targets`, with a class more than `drift_band` points away marked. Any
symbol missing from `asset_classes` is *named*, rather than left inside an
`(unclassified)` row whose size says nothing about what to add. Under it, the largest
funds summed across accounts — the concentration a class table hides.

Every share is of what the positions are worth. Cash sitting in an account balance and
in no position is named on its own line under the total rather than folded in, the
same split the brief's value tile makes. It is called cash, or borrowing when negative, only when
every account and every position stated a value; with one missing, the two totals are
printed side by side and the difference is not named, since it may be the missing
figure. A position with no symbol is grouped only with others in its own account. Accounts are counted by identity, so two
accounts an alias gave one name are still two.

**Overlap** is two different things, reported apart:

- *One index under several symbols.* Declared in `[ALLOCATION] tracks`, because no
  source names a fund's benchmark and a guess from the fund's name would group a growth
  fund with its index. Where the members have stated ratios, it prints what they cost a
  year and what the same money would cost at the cheapest of them.
- *One symbol in several accounts.* Not a problem in itself; it is listed because no
  broker can show it.

**Fees** are dollars a year, value-weighted, over the funds with a stated
`[FEES] expense_ratios` line. A fund with none is listed as unpriced rather than priced
at zero, and the total says what share of the invested money it covers — a fund nobody looked up
is not a free fund. A fund above `[FEES] flag_above` is named, largest annual cost first.

## Configuring it

```ini
[ALLOCATION]
asset_classes =
    FXAIX = US Stock
    VOO = US Stock
    C Fund = US Stock
targets =
    US Stock = 80
    Bond = 20
drift_band = 5
tracks =
    FXAIX = S&P 500
    VOO = S&P 500
    C Fund = S&P 500

[FEES]
expense_ratios =
    FXAIX = 0.015
    VOO = 0.03
flag_above = 0.25
```

`tracks` is list-valued, one entry per indented line, like the rest of these. How
finely to group is your call: the label is only a group name, and two symbols sharing
one are reported as the same money held twice. "US Stock Market" on both VTI and an
S&P 500 fund says you count their large-cap overlap as one holding.

`flag_above` is a percentage, read the way the ratios are written. A quarter of a
percent by default, which every broad index fund passes and an actively managed fund
or an old share class does not.

## What it does not do

**It does not recommend.** It states distances and costs; the cheaper fund in an
overlap is often not on a 401k's or a TSP's menu, and what to sell is not a decision
this tool has any business making.

**A finding is not a failure.** The command exits `1` only when a broker's database
could not be read, because then every share it prints is short by that money. A class
outside its band or a dear fund exits `0`, or a 401k with one costly fund and nothing
cheaper offered would fail every day. The alerting that *should* be loud about drift
belongs to a scheduled check, not to the report.

**One currency.** Positions in anything but USD, or with no value reported, are left
out and counted on the last line rather than added at face value or as nothing.
