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
  529 portfolio name have no market price that Wealthfolio can fetch. Importing
  by hand, add it in Wealthfolio as a manual asset and set its price there. The
  [nightly push](#pushing-every-night) does both for you, every day.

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
| `INTEREST` | `INTEREST`, or `FEE` when it was charged to you |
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

To keep Wealthfolio current by hand, run the command after the nightly sync and
import the new snapshots. Each snapshot is dated, so Wealthfolio builds a history
from them. To have it done for you, read on.

## Pushing every night

```bash
uv run stonksmithdb wealthfolio --push       # write the files, then save into Wealthfolio
uv run stonksmithdb wealthfolio --set-token  # once: store Wealthfolio's access token
```

`--push` writes the files exactly as above, then saves each account you name
straight into a running Wealthfolio, so the dashboard is current the morning after
the nightly sync and nothing is imported by hand. The nightly agent runs it after
the backup. It uses Wealthfolio's own local MCP server (Settings, *AI agent
access*) and seven of its tools: `get_accounts`, `get_holdings_snapshots` and
`get_asset` to read; `prepare_holdings_snapshot` then `commit_holdings_snapshot`,
the preview and save behind Wealthfolio's holdings form; and
`prepare_quote_import` then `commit_quote_import`, the preview and save behind its
price editor. Nothing writes to Wealthfolio's database by any other route. The
tools are from Wealthfolio's
[MCP server guide](https://wealthfolio.app/docs/guide/mcp-server/) and its source,
as of December 2026.

### The daily dashboard

Set up once, the push keeps every named account in Wealthfolio at the value
StonkSmith has for it, each morning:

- **Tickers are priced by Wealthfolio** from its market data providers, as they
  would be for any account. The push sends units, cash and cost.
- **Funds that are not tickers are priced by StonkSmith.** TSP's `C Fund` and
  `L 2050` and a 529 portfolio have no price anywhere Wealthfolio can fetch, so
  each night the push saves the unit price StonkSmith valued the fund at, on the
  snapshot's date. Wealthfolio's charts and returns then follow those funds the
  way they follow a ticker, instead of holding the first price forever.
- **A fund that is not a ticker is created by the push.** The first time it sees
  one, it adds it to Wealthfolio as a hand-priced asset. So TSP, which is nothing
  but such funds, goes straight into an empty Wealthfolio account with no import
  at all.
- **Every account is accounted for.** The printout ends by naming any account in
  the workspace that no `[WEALTHFOLIO] accounts` line names, so the dashboard
  cannot quietly leave one out.

### Setting it up, once

1. **Create one Wealthfolio account per StonkSmith account**, in **Holdings**
   mode, that no broker connection syncs. **For an account with tickers in it,
   import its holdings file by hand once**, as above. That is where Wealthfolio's
   importer confirms each ticker's exchange, which the push then reuses. It never
   guesses one. An account with no tickers, such as TSP, needs no import.
2. **Turn the server on.** In Wealthfolio, open Settings, *AI agent access*,
   enable it, and turn on *Start automatically*.
3. **Create a token** there with exactly these scopes: *Accounts (read)*,
   *Holdings & value (read)*, *Holdings — write*, and *Market data — write* if any
   account holds a fund that is not a ticker. Nothing else is used, so nothing
   else should be granted. A token made before 2.1.0 without the last one keeps
   working for every account of tickers alone. Then store it:
   `uv run stonksmithdb wealthfolio --set-token`. It is read from a prompt that
   does not echo, never from the command line, and kept in the OS keyring.
4. **Name the accounts** in `~/.stonksmith/stonksmith.conf`, with the label the
   export prints on the left and the account's name in Wealthfolio on the right:

   ```ini
   [WEALTHFOLIO]
   accounts =
       Demo Brokerage / Joint Brokerage = Joint Brokerage
       TSP / Thrift Savings Plan = TSP
   ```

   Only these accounts are pushed. Wealthfolio caps a name at 50 characters, which
   is why this is a mapping. The split is on the last `=`, as for
   `[ACCOUNTS] aliases`.

### Fund codes and cash sweeps

The push tells a fund from a ticker by a space in its name, and two kinds of
symbol have none and are still not tickers. Name them, one per line:

```ini
[WEALTHFOLIO]
hand_priced =
    52901
    P4Q2
cash =
    FCASH
```

- **`hand_priced`** is for a plan's fund code that no exchange lists, such as a
  529 portfolio's number or a 401(k) fund's code. Wealthfolio's importer can
  never confirm one, so without this the account waits for an import that
  cannot work. Named here, the code is pushed like TSP's funds: created in
  Wealthfolio as a hand-priced asset the first time, and priced by StonkSmith
  every night after. It needs the token's *Market data — write* scope.
- **`cash`** is for a broker's cash sweep that arrives as a position, such as
  Fidelity's `FCASH`. Its value goes into the account's `$CASH` row, in the
  files as well as the push, so it is never a holding nor a symbol to import.

Case is ignored in both. Each applies to every account that holds the symbol.

### A self-hosted Wealthfolio

Wealthfolio also runs as a web server, in Docker on a home lab for example. That
server serves the same MCP tools at `/mcp`, but writes no `mcp.lock`, so the push
cannot find it by itself. Name it instead:

```ini
[WEALTHFOLIO]
url = https://wealthfolio.example.lan
ca_file = ~/.stonksmith/lab-ca.pem
accounts =
    TSP / Thrift Savings Plan = TSP
```

- **Turn its MCP endpoint on.** Start the server with `WF_MCP_ENABLED=true`.
  Wealthfolio refuses that on a network address unless its password is set
  (`WF_AUTH_PASSWORD_HASH`), so the token page cannot be reached signed out. If
  the web UI says *AI agent access is off on this server*, this is the setting.
  `WF_MCP_ALLOWED_HOSTS` set to the server's name pins the `Host` it answers to,
  and is worth setting. Behind a reverse proxy, nothing else is needed: `/mcp` is
  on the same origin as the web app.
- **Create the token in the web UI**, under Settings, *AI agent access*, with the
  scopes in step 3 above, and store it with `--set-token` as before. One token is
  kept, so a machine pushes to the server or to the desktop app, not both.
- **`url` must be https.** Plain http is accepted only to `127.0.0.1` or `[::1]`,
  where it never leaves the machine; not `localhost`, which is a name. A URL with a
  user, a query or a fragment is refused. `/mcp` is added when the URL does not
  already end in it.
- **`ca_file` is for a private CA**, such as a home lab's own. Python does not read
  the macOS keychain, so a CA trusted there is not trusted here. Download the CA's
  root certificate, check its fingerprint against the CA's own copy, and name the
  file. When it is set, it is the only CA the server is verified against.
- **A server that cannot be reached fails the run**, unlike a closed desktop app,
  because a server is meant to be up. So does one with its MCP endpoint off, or a
  certificate that does not verify, which the printout says, naming `ca_file`. A
  laptop away from home fails for the same reason, and it should: the dashboard
  did not move that night.
- **A `url` that is refused stops the push.** It does not fall back to the desktop
  app.

`tests/test_wealthfolio_push_reaches_a_server_only_over_https.py` checks these
claims.

### What it saves, and what it will not

- **A snapshot replaces that date's holdings in Wealthfolio**, and a position left
  out of it is a position sold. So an account is pushed only when every ticker in
  it is an asset Wealthfolio already holds in that account. A new ticker, such as
  a fund bought this week, leaves the whole account alone, and the printout names
  it: import that account's file by hand once, and the next push includes it. A
  new fund that is not a ticker is the exception, because it has no listing to
  confirm: it is created as a hand-priced asset.
- **Only a hand-priced asset is given a price.** The push asks Wealthfolio which
  assets it prices by hand and saves prices for those alone, so a ticker keeps
  its provider's prices. A fund code with no space in it, such as a 529 code,
  reads as a ticker and needs one import by hand; once Wealthfolio has it as a
  manual asset, the push prices it like any other.
- **StonkSmith's price for the day wins.** If Wealthfolio already holds a
  different price on the snapshot's date, the push replaces it: it is either the
  first price Wealthfolio took from the average cost, or a figure StonkSmith has
  since revised. A price Wealthfolio's preview refuses stops that account's
  prices, and none of them is saved.
- **A cost StonkSmith does not know is carried** from Wealthfolio's stored
  position. Sending zero would book the whole position as gain.
- **Cash is always sent**, as the `$CASH` row or as no cash. Wealthfolio reads a
  missing cash list as "keep yesterday's", which would hide a withdrawal.
- **Wealthfolio previews first, and a preview with errors is never saved.** The
  errors are printed.
- **The printout is counts**: positions saved, added, changed and removed, funds
  created and prices saved, never a quantity, a price or a balance.

### When it does nothing, and when it fails

| What happened | Exit |
| --- | --- |
| No accounts are named | `0`, says so |
| Wealthfolio is closed, or its server is off | `0`, says so. The files are still current |
| No token is stored, or Wealthfolio refuses it | `1`. Create a new token; Wealthfolio's tokens are not renewed |
| A named account was not pushed: no such Wealthfolio account, two with that name, not in Holdings mode, synced by a broker, a new ticker, or a refused preview | `1`, with the reason. The other accounts are still pushed |
| A snapshot was saved but its prices were not: a refused price, or a token without *Market data — write* | `1`, with the reason, and the scope named when that is it |
| A workspace account is named by no `[WEALTHFOLIO] accounts` line | `0`. The printout names it |

On macOS the token is in the login keychain, so run this from the LaunchAgent and
not from cron, for the reason given in
[*The Wealthfolio step refreshes the dashboard*](scheduling.md#the-wealthfolio-step-refreshes-the-dashboard).

**A failure reaches you that night, not just the log.** Each `--push` writes
whether it worked to `~/.stonksmith/health.json`, and the `alerts` step that runs
after it posts *The Wealthfolio push failed* when it did not, or *The Wealthfolio
push needs a sign-in or reconnect* when the token is missing or refused. Both
are held for `[ALERTS] repeat_days` like every other alert, and forgotten the
night a push works. A closed desktop app is not a failure, so it posts nothing.
See [*Health alerts for the steps
themselves*](scheduling.md#health-alerts-for-the-steps-themselves).

### The token goes only to Wealthfolio

Wealthfolio's server listens on `127.0.0.1` port 8639 if that is free and on a
random port if not, and writes the port it got to `mcp.lock` in its app data
directory (`~/Library/Application Support/com.teymz.wealthfolio` on macOS). The
push never assumes 8639. Anything on the machine can listen there while
Wealthfolio is closed, and a client that assumed the port would hand it the
token. So:

- the port comes only from `mcp.lock`, opened without following a link, and
  trusted only if it is a regular file this user owns and nobody else can write;
- the process the file names must be running, and on macOS and Linux it must be
  this user's;
- `/health` must answer as Wealthfolio's MCP server before the token is sent;
- the HTTP client ignores `HTTP_PROXY` and similar settings and follows no
  redirect, so the request cannot leave the machine.

If any of these fails, the push reports that Wealthfolio is not running and sends
nothing. None of this applies to a server named by `[WEALTHFOLIO] url`: the URL is
where the token goes, and TLS is what proves the server is that name, as
[*A self-hosted Wealthfolio*](#a-self-hosted-wealthfolio) says. `tests/test_wealthfolio_push_saves_only_what_it_can_name.py` checks each
claim in this section against a fake Wealthfolio built from the tools' published
schemas. It has not been run against a live Wealthfolio from this repository's CI.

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
