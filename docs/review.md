# The year in review

```bash
uv run stonksmithdb review        # last year in January, this year after that
uv run stonksmithdb review 2026   # any year with something recorded
```

A balance that rose by $10,000 is good news or no news, depending on how much of it you
deposited. `review` takes one year and answers that: what you added, what the market
did, and whether an index fund would have done better with the same money. Dividends,
fund fees and the savings rate sit underneath.

It needs no login and writes nothing: it is one of the `READ_ONLY_COMMANDS`. It makes
one request, for the index fund's prices, described under
[*Against an index fund*](#against-an-index-fund).

## What it prints

An invented household:

```
[+] 2026 in review: 2026-01-01 to 2027-01-01

    First readings              $100,000
    Money added, net             $12,000
    Investment growth             $9,000
    Last readings               $121,000

[+] Of the $21,000 increase, 57% was money you added and 43% was growth.
[+] Return on the money at work: +8.5% over the span, not annualised.
[+] The same money on the same days in VTI, dividends reinvested, would have grown $10,500: you were $1,500 behind.
```

A table follows with the same four figures for each account, then the income, fee and
saving lines. First readings plus money added plus growth always equals last readings.

## Where the year starts and ends

The year ends on the last reading dated 1 January or earlier. Markets are closed that
day, so a reading taken then is the year-end close, and it includes money that arrived
on 31 December.

It starts on the last reading before the year began, if one was taken in the 30 days
before. Otherwise it starts on the account's first reading of the year. **An account you
began tracking in August is reviewed from August**, and the report says so at the top.
Earlier deposits are already inside that first reading, so they are not counted as added.

Old balances cannot be fetched later. Old movements often can, as far back as the
brokerage shares them, which fills in the income line:

```bash
uv run stonksmith snaptrade -M snaptrade --history-days 400
```

## Money added, or growth

The last column of the table says how each account was split.

| By | How | Where it applies |
| --- | --- | --- |
| `log` | Deposits, withdrawals and transfers the broker recorded | Accounts with a movement log, such as SnapTrade's |
| `units` | A price change on units already held is growth; the rest of the change was added | Accounts with unit counts and prices but no complete log, such as TSP |
| `-` | Not split | Accounts with neither. Left out of added, growth and the return |

What to know about each:

- **By `units`, a reinvested dividend counts as added**, because it arrives as extra
  units. The report repeats this when it applies.
- **By `units`, an old unit count hides deposits.** TSP units come from your last
  statement. When the count is more than 45 days older than the last reading, the
  account is named: anything paid in since is missing from both its added figure and its
  balance. See [*TSP*](brokers.md#tsp).
- **By `log`, a deposit made on the last day** may be in the log before it is in the
  balance, which makes growth look smaller by that amount until the next reading.
- **A log with a gap at either end is not trusted.** If units move more than a week
  before the log's first entry or after its last, or a transfer arrived with no dollar amount or price, the account is
  split by `units` instead, or not split when it has none.
- **A stock split is neither.** When units and price move opposite ways by a whole
  multiple, such as 2 for 1 or 3 for 2, nothing was added. When it looks like a split but
  the units do not divide evenly, the account is not split by `units`.
- **Only dollars are measured.** Holdings priced in another currency are not split by
  `units`, and a deposit made in one rules out the `log`, because `review` knows no
  exchange rate.
- **A redemption is a sale when it names a fund**, and the money is still in the account.
  One that names none, as a 529 plan's page lists it, counts as money withdrawn.
- **A movement type nothing recognises** is listed with its total, not guessed at.
- **History sent twice counts once.** An aggregator can send its history again under new
  ids. A run that repeats movements from two or more days is taken as that. Otherwise two
  equal deposits on one day are two deposits.

The return is the **Modified Dietz** method: growth divided by the money at work, where
each deposit counts for the share of the span it was invested. It is never annualised,
because five months scaled up to a year is a forecast.

## Against an index fund

The comparison buys the index fund with your opening balance, then buys or sells more on
each day you added or withdrew money, and reinvests its dividends.

```ini
[REVIEW]
benchmark = VTI
```

VTI is the whole US stock market. If you hold bonds or international funds you are not
trying to match it, so name a fund that looks like your portfolio, such as `VT`.

**The request sends the ticker and two dates, and nothing about you**, to the same public
chart feed the [manual accounts](brief.md#accounts-you-can-see-but-cannot-scrape) use.
Leave `benchmark` blank for no comparison and no request. If the feed does not answer,
or has no price within a week of a day that needs one, that line says so and the rest of
the report stands.

**The answer is often a range.** A balance read before the day's prices are out holds the
previous close, and nothing stored says which one it held. `review` prices
each account's first and last reading both ways and prints the least and the most. A 2% day at the start of a short span can make that
range wide. Readings taken when markets were closed have only one answer.

## Dividends, fees and saving

- **Dividends, capital gains and interest** come from movement logs. Accounts without one
  are counted in a note. This income is already inside growth, not on top of it. The
  line can reach back before an account's first reading, because a log often does.
- **Fund fees** are an estimate: each holding's value, times its ratio in `[FEES]
  expense_ratios`, for the days it was held. Funds take this out of their price, so it
  too is already inside growth. Symbols with no stated ratio are named.
- **The savings rate** is for the full months of that year that
  [`stonksmith monarch -M cashflow`](cashflow.md) has read.

## When it fails

It exits non-zero when nothing was read that year, or when a broker's database could not
be opened, because every total would then be short by that account. An account in another
currency is named and left out, since nothing here converts one.
