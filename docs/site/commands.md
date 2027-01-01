# Commands

StonkSmith has two working commands. `stonksmith` runs a broker against an
account and writes what it reads to that broker's database. `stonksmithdb`
works from the databases alone: the shell, the sheet, the brief, the reports
and the backups. Everything below is written for a clone (`uv run ...`); drop
the `uv run` if you installed from PyPI.

Every command exits `0` when it did its work and `1` when it did not, so a
scheduler can tell. [*Exit codes*](../../README.md#exit-codes) has the detail.

## Syncing accounts

| Command | What it does | Page |
| --- | --- | --- |
| `stonksmith <broker> -L` | List the modules a broker can run | [Brokers](../brokers.md) |
| `stonksmith <broker> -M <module>` | Log in, read the accounts, write them to the database | [Brokers](../brokers.md) |
| `stonksmith monarch -M monarch --sign-in` | The one browser sign-in Monarch needs | [Monarch](../brokers.md#monarch) |

The brokers are `snaptrade`, `monarch`, `schwab529plan`, `tsp` and `manual`.
`--quiet` prints failures only, which is what an unattended run wants;
`--verbose` and `--debug` print more. All three work on either side of the
broker name.

## Reading what you have

| Command | What it does | Page |
| --- | --- | --- |
| `stonksmithdb` | The database shell: stored credentials, accounts, snapshots, workspaces | [The database](../database.md) |
| `stonksmithdb brief` | What changed since the last brief, rendered and opened in your browser | [The morning brief](../brief.md) |
| `stonksmithdb stale` | Report any account nothing has refreshed in a week | [below](#stale) |
| `stonksmithdb audit` | The asset mix across every account, one index held under several tickers, and what the funds cost | [Audit](../audit.md) |
| `stonksmithdb harvest` | Losses in taxable accounts worth harvesting, and the purchases that would make one a wash sale | [Harvest](../harvest.md) |
| `stonksmithdb cashflow` | Income, spending, saving and net worth by month, as Monarch reports them | [Cash flow](../cashflow.md) |
| `stonksmithdb review` | One year: deposits against growth, the same money in an index fund, and dividends, fees and savings rate | [Year in review](../review.md) |
| `stonksmithdb retirement` | A military retired pension beside the portfolio, and the odds the two fund a target income | [Retirement](../retirement.md) |
| `stonksmithdb dividends` | Refresh what each holding pays per share, for the brief | [The brief](../brief.md#two-dividend-figures-and-they-are-not-the-same-claim) |

## Sending it somewhere

| Command | What it does | Page |
| --- | --- | --- |
| `stonksmithdb sheet` | Rewrite the Google Sheet from the databases, without scraping | [The sheet](../sheet.md) |
| `stonksmithdb verify` | Check what a successful sheet write cannot show | [The sheet](../sheet.md) |
| `stonksmithdb wealthfolio` | Write CSV files for Wealthfolio's importer; `--push` saves each night's snapshot into a running Wealthfolio | [Wealthfolio](../wealthfolio.md) |
| `stonksmithdb alerts` | A desktop notification for a sharp move, a stale account, drift past its band, or a scheduled step that failed or needs a sign-in | [below](#alerts) |

## Keeping it safe

| Command | What it does | Page |
| --- | --- | --- |
| `stonksmithdb backup` | Encrypted backups of every workspace, and `drill`, `restore` and `keygen` | [Backups](../backups.md) |
| `stonksmithdb vacuum` | Rebuild the databases so pages freed by deletes stop carrying old data | [The database](../database.md#vacuum-and-why-it-is-not-on-the-schedule) |

Running all of this unattended, every night, is the [Scheduling](../scheduling.md)
page.

## `stale`

```bash
uv run stonksmithdb stale        # anything older than a week
uv run stonksmithdb stale 3      # or older than three days
```

It exits `1` when any account's as-of date is missing, unreadable or older than
the limit. No login and no network: it reads the databases. That is the one
question a schedule cannot otherwise ask, because every other step reports when
it *breaks*, and none reports when it stops happening.
[*The freshness step*](../scheduling.md#the-freshness-step-is-the-one-that-catches-silence)
is the detail.

## `alerts`

```bash
uv run stonksmithdb alerts        # post anything new
uv run stonksmithdb alerts peek   # print what would be posted, record nothing
uv run stonksmithdb alerts test   # check this machine can post at all
```

Thresholds live under `[ALERTS]` in the [configuration](../../src/stonksmith/etc/stonksmith.conf).
A standing alert is posted once and then held for `repeat_days`, and the banner
leaves out dollar amounts and account names unless `show_details` asks for
them. [*The alerts step*](../scheduling.md#the-alerts-step-is-the-one-that-reaches-a-person)
is the detail.
