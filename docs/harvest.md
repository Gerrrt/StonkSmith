# The tax-loss harvesting finder

```bash
uv run stonksmithdb harvest
```

Selling a position at a loss in a taxable account books the loss against your gains,
and up to $3,000 a year of ordinary income. Buy the same security within 30 days
either side of that sale, though, and the loss is a **wash sale** under IRC 1091: it
is not allowed now, and moves into the basis of the new shares. If the purchase lands
in an IRA or a Roth, there are no new taxable shares to move it into, and
[Rev. Rul. 2008-5](https://www.irs.gov/pub/irs-drop/rr-08-05.pdf) says the loss is
simply gone.

That second case is the one no single broker can catch. The brokerage that reports
the sale cannot see the Roth reinvesting a dividend into the same fund, or the 401k
contribution that buys it on payday, or the monthly deposit into a manual account. So
`harvest` reads every account in the workspace, as `audit` does, and reports two
things: the losses in your taxable accounts, and every purchase anywhere that would
turn one of them into a wash sale.

It reaches no network, needs no login, and writes nothing, the config file included:
it is one of the `READ_ONLY_COMMANDS`. Summarised in the README under
[*Where the data goes*](../README.md#where-the-data-goes).

## What it prints

From the demo's invented household (`uv run stonksmith-demo`):

```
[*] Harvest: 1 position at a loss of at least $100.00 in 1 taxable account, -$1,344.20 in all; 1 clear of the wash-sale rule today
[+] BND in Joint Brokerage: -$1,344.20 (-$1,344.20 holding period unknown; whole position, from its cost basis)
      After a sale today, buy no BND in any account, reinvested dividends included, before 2027-01-07.
[*] Net capital losses offset up to $3,000 of ordinary income a year ($1,500 married filing separately); the rest carries forward.
[*] A report, not advice: it never sells, and specific-lot sales or a tax adviser may do better.
```

A position with something in its way reads like this instead:

```
[-] VXUS in Brokerage: -$2,000.00 (-$2,000.00 long-term; 1 lot at a loss, FIFO)
      [-] VXUS in Roth IRA, 2026-11-07: 2 units bought (BUY) -- not a taxable account, so the loss is lost for good
      [!] IXUS in Roth IRA, held: follows Intl too; may be substantially identical
      A sale today would be a wash sale. Clear the purchases above first, or wait until they fall out of the window.
      After a sale today, buy no VXUS in any account, reinvested dividends included, before 2027-01-07.
```

`[+]` is a loss that is clear today. `[-]` has at least one **conflict**, a purchase
that makes a sale today a wash sale. `[!]` is a **caution**, something that might, or
could later.

### What counts as a conflict

- **A purchase of the same symbol in the last 30 days, in any account.** A purchase in
  a tax-advantaged account says the loss would be lost for good, not deferred.
- **A dividend reinvested in the same symbol, in any account, in the last year.** The
  next one is a purchase nobody places, and it lands in the window as surely as one
  somebody did. Turn reinvestment off there before selling.
- **A monthly purchase the config schedules.** A `[MANUAL] contributions` line into a
  manual account whose first symbol is the one sold, and the TSP fund when `[TSP]` contributions are
  set.

The account's own purchases are handled the way the rule treats them. When the sale
takes every share in the account, a recent purchase there is among the shares sold
and replaces nothing. When a newer lot at a gain stays behind, it does replace the
losing lots, and is a conflict.

### What counts as a caution

- **The same symbol held in another account.** Holding is not buying, so it is not a
  conflict today. But an automatic contribution or a rebalance there in the next 30
  days would be.
- **A different symbol that follows the same index**, by `[ALLOCATION] tracks`. Whether
  VOO and IVV are "substantially identical" is a question the IRS has never answered,
  so the report names the pair and does not judge it.

### Lots and holding periods

The rate on a loss depends on whether it is short-term (held a year or less) or
long-term, so the finder works per lot where it can. It replays the account's
recorded purchases and sales first in first out, which is what a broker assumes when
told nothing, and keeps the losing lots with their dates. It only trusts that replay
when the units it ends with match the units held, and every purchase says what it
cost. A transfer in, a split, or history older than the source's window leaves the
count short or over, and a lot list built on that would date a loss to the wrong year.
Then the finder uses the position's own cost basis, reports the whole position, and
says the holding period is unknown.

A position with neither a cost basis nor a full history is listed as not checked,
rather than left out.

## Configuring it

```ini
[TAX]
taxable_accounts =
    Schwab / Individual Brokerage
min_loss = 100
```

**Nothing is taxable until you name it.** No source reliably says whether an account
is a brokerage or an IRA, and the two wrong guesses do not cost the same. Calling an
IRA taxable would offer a loss that does not exist, so the finder checks nothing until
this is set, and lists the account labels in the workspace to copy from.

`taxable_accounts` is list-valued, one "Source / Account" label per indented line,
spelt the way `[SNAPTRADE] exclude_accounts` and `[ACCOUNTS] aliases` spell them. An
account still matches under its alias. A line that matches no account is reported,
since a typo would otherwise make a brokerage silently not taxable.

Every account, taxable or not, is still searched for wash-sale purchases. That is the
point of the feature.

`min_loss` is the smallest loss, in dollars, worth a line. A hundred by default. Losses
under it are counted on one line.

## What it does not do

**It does not trade or advise.** It states losses, purchases, and the first day a
repurchase is clear. Whether to sell, and what to hold in the meantime, are your
decisions.

**It sees only what StonkSmith records.** A spouse's accounts are covered by the wash-sale
rule too, and a purchase in an account no broker here reads is invisible. A trade
placed today does not show until the next sync.

**It assumes a sale today.** The window and the holding periods are computed from the
day it runs.

**A finding is not a failure.** The command exits `1` only when a broker's database
could not be read, because then that broker's purchases could not be checked, and an
unchecked purchase is the exact wash sale this looks for. A conflict exits `0`.

**One currency.** Positions in anything but USD are left out.
