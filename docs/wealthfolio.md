# Wealthfolio as the dashboard

```bash
uv run stonksmithdb wealthfolio                 # into ~/.stonksmith/exports/wealthfolio
uv run stonksmithdb wealthfolio ~/Desktop/wf    # or anywhere you name
```

[Wealthfolio](https://wealthfolio.app/) is an open-source, local-first desktop app
for tracking investments, with good charts and no account to sign up for. It is a
dashboard. StonkSmith does the work that it does not: the syncs from SnapTrade,
Monarch, the 529 portal, TSP and the manual accounts, the
[harvest finder](harvest.md), the [retirement odds](retirement.md), the
[audit](audit.md), the backups and the hardening.

This command connects the two without rewriting either. It writes every account
in the workspace as CSV files in the format Wealthfolio's importer documents, and
you import them. Nothing here talks to Wealthfolio. There is no plugin, no network
call and no credential.

The format is from Wealthfolio's own
[CSV import guide](https://wealthfolio.app/docs/guide/csv-import/) and
[activity types](https://wealthfolio.app/docs/concepts/activity-types/), as of
December 2026.

## What it writes

Two files per account, named after the account's `Source / Account` label (with
your `[ACCOUNTS] aliases` applied), lowercase, with anything that is not a letter
or digit turned into a dash:

| File | Wealthfolio mode | Columns |
| --- | --- | --- |
| `<account>.holdings.csv` | **Holdings** | `date,symbol,quantity,avgCost,currency` |
| `<account>.activities.csv` | **Transactions** | `date,symbol,quantity,activityType,unitPrice,currency,fee,amount` |

The column names are Wealthfolio's own field names, so its importer maps them
without a mapping step.

What it prints is counts and reasons, never a dollar figure, so a cron mail or a
log is safe to read:

```
[*] Wealthfolio files in /Users/you/.stonksmith/exports/wealthfolio
[+] demo-brokerage / Joint Brokerage: 3 holding rows, 0 activities -> demo-brokerage-joint-brokerage.*.csv
[+] tsp / Thrift Savings Plan: 1 holding rows, 0 activities -> tsp-thrift-savings-plan.*.csv
    [!] 'L 2050' is not a ticker, so Wealthfolio needs a manual price for it
```

### The holdings snapshot

This is the file to use for nearly every account. It is one row per position in
the account's newest snapshot, dated on the date the source gave for it (or the
date of the run, for a source that gives none).

- **Cash is a `$CASH` row**, whatever the balance is worth beyond its positions.
  So the account's total in Wealthfolio is its total in StonkSmith. An account that
  reports only a balance and no positions is all `$CASH`.
- **A position with no symbol or no unit count is counted as cash at its value**,
  and the printout says so. Leaving it out would make the Wealthfolio total short
  by that much, with nothing to say why.
- **Two positions in one fund are one row.** TSP's estimated contributions sit
  beside the recorded units as a second holding of the same fund. `avgCost` is the
  total cost over the total units, and is left blank unless every part had a cost.
- **A fund code that is not a ticker is written as it is.** TSP's `L 2050` and a
  529 portfolio name have no market price that Wealthfolio can fetch. Either rename
  the symbol in the importer's symbol-mapping step, or add it in Wealthfolio as a
  manual asset and set its price there.

### The activities log

This file is written only for an account StonkSmith holds movements for. Today
that is SnapTrade and the 529 plan. Wealthfolio's Transactions mode rebuilds
holdings from the log, so **use it only for an account whose whole history the
log holds.** SnapTrade returns a limited window, so an account older than that
window will show the wrong quantities and the wrong returns if you use this file.
For an account like that, import the snapshot.

The movement types map like this. Whole words are matched, not substrings, and the
rules are checked in this order:

| Source says | Wealthfolio gets |
| --- | --- |
| `STOCK_DIVIDEND`, `SPLIT`, `TRANSFER`, any option event | left out and counted |
| anything with `TAX` or `WITHHOLDING` | `TAX` |
| anything with `FEE` or `COMMISSION` | `FEE` |
| `SELL`, `SOLD`, `REDEMPTION` | `SELL` |
| `BUY`, `PURCHASE`, `REI`, `REINVEST` | `BUY` |
| `DIVIDEND`, `DISTRIBUTION` | `DIVIDEND`, with its symbol |
| `INTEREST` | `INTEREST` |
| `CONTRIBUTION`, `DEPOSIT` | `DEPOSIT`, then a `BUY` if it bought units |
| `WITHDRAWAL` | `WITHDRAWAL` |

Three of these rules are deliberate:

- **A reinvestment is a plain `BUY`, not `DIVIDEND` with `DRIP`.** SnapTrade
  reports the cash dividend and the reinvested purchase as two movements. A DRIP
  row would record the income a second time. Wealthfolio's guide says the same
  thing: import a dividend and a buy, or one DRIP row, but not both.
- **Tax and fees are checked first**, so "Dividend Tax" is a `TAX` and
  "Contribution Fee" is a `FEE`.
- **A 529 contribution that bought units is two rows**: the deposit and the
  purchase. As one `DEPOSIT`, the account would hold the cash forever and never
  the fund.

A movement that cannot be written correctly is left out, and the printout counts
it with the reason. That covers a movement with no date, a trade with no units or
price, and a type with no Wealthfolio match. Writing such a row would give the
importer a row it might flag, or worse, accept with the wrong numbers.

## Importing

1. In Wealthfolio, create one account for each StonkSmith account. Choose
   **Holdings** tracking for the snapshot, or **Transactions** for the log (see
   above for when the log is safe to use).
2. Choose **Import CSV**, select that account, and drop the matching file.
3. Go through the review steps. Confirm any new symbols, and map any fund code
   that is not a ticker.
4. Import. Running the same file again is safe: Wealthfolio skips exact duplicates
   by date, symbol, quantity, price, amount and type.

To keep Wealthfolio current, run the command after the nightly sync and import
the new snapshots. Each snapshot is dated, so Wealthfolio builds a history from
them.

## What it writes, and where

- The directory defaults to `~/.stonksmith/exports/wealthfolio`. It is created
  with mode `0700` and each file with mode `0600`, from the moment the file exists,
  because every file states positions and balances. Each run overwrites the files
  for the accounts it writes.
- A file is opened with `O_NOFOLLOW`, so a symlink planted at an export filename is
  refused rather than followed to overwrite whatever it points at.
- Filenames are made only of letters, digits and dashes, so an account name cannot
  carry a path out of the directory. Two accounts whose names reduce to the same
  filename get `-2`, `-3` and so on, rather than one overwriting the other.
- It is one of the `STATE_ONLY_COMMANDS`: it runs no setup and writes no config,
  and the only files it writes are its own exports. Opening the databases still
  applies a pending migration, as every reader does.
- It exits `1` if a broker's database could not be read. It still writes the
  accounts it could read, but the Wealthfolio total would be short by a whole
  broker, and a scheduled export that exited `0` would hide that.

The test file `tests/test_wealthfolio_export_adds_up_to_the_portfolio.py` checks
each of these claims.
