# Scheduling

Everything cron needs has been in the tree for a while. A failed run exits non-zero,
`--quiet` says only what went wrong, and `exclude_accounts` lives in config rather than
in a flag precisely because a run from cron has nobody to remember one. What was missing
is the part that cannot be inferred from any of that: **the five brokers do not schedule
alike, and one of them cannot be scheduled as a scrape at all.**

That gap is the whole reason this file exists. A scheduling section that lists five
brokers and quietly fails on one is worse than no scheduling section, because the failure
is not loud once and then over. It is loud every night, and a cron job that errors every
night gets muted — after which the portfolio has stopped updating and nothing says so.
The muting is the bug, and it is caused by the documentation rather than by the code.

**This file is the record.** The README summarises it in one place — the
[*Scheduling*](../README.md#scheduling) section under *Usage* — and that summary is
derived from here rather than maintained
beside it. Change what a broker can do unattended here, and change it there in the same
pass.

**And this file is about what a schedule can carry, not about whether a parser works.**
`docs/live-verification.md` records which of StonkSmith's claims a live run has settled.
This one records which of them a run with no human in front of it can make at all. The
two overlap at exactly one row and it is called out below, but they answer different
questions and a claim proven in one is not proven in the other.

---

## What a schedule already had

Three things, none of them added for this and all of them load-bearing:

- **A failed run exits non-zero.** `1` when a module reported it did nothing, could not
  log in, or never reached the database; `130` for an interrupt, kept distinct so a
  scheduler can page on a real failure and shrug at Ctrl-C. The
  [*Exit codes*](../README.md#exit-codes) table in the README is the reference.
- **`--quiet` reports failures only.** Which is what an unattended run wants: cron mails
  on output, so a run that says nothing when it worked is a run that only mails when it
  did not.
- **`exclude_accounts` is config, not a flag.** A standing overlap between two brokers
  that can both reach one account has to be stated once, somewhere a scheduled run reads
  it without being told.

What no amount of that settles is which brokers can run with nobody watching.

---

## The five, and what each can do unattended

| Broker | On a schedule | Why |
| --- | --- | --- |
| `tsp` | Yes | No credential in the daily path. Units are config, prices are a public file |
| `snaptrade` | Yes, until the connection expires | An API key, and a browser step every few weeks to renew it |
| `schwab529plan` | Yes | Posts a form with a stored credential. No browser, no bot detection, no session to keep |
| `manual` | Yes | Nothing to log in to. A configured unit count times a published close |
| `monarch` | Yes, until Monarch refuses the refresh token | One browser sign-in, then OAuth refresh. Reads Ally Invest |

The first three are the uninteresting rows, and they are uninteresting on purpose: put
them in a crontab and they work. `manual` joins them for TSP's reason rather than its
own — no credential in the path, so nothing can expire. `ally` used to be the one row
that was not a plain yes; it went in 2.0, and `monarch` reads that account instead.

`manual` is the row for an account no program can reach at all: a plan portal with no API,
no scrapeable page and no export, whose only way out is a transfer. Leaving one out makes
every total short by its value while looking complete. It stores a **unit count, never a
balance**, on the rule the `[TSP]` config comment states in a line — a balance is true for
one day and would silently rot, while units move only when money does. See
[`docs/brief.md`](brief.md#accounts-you-can-see-but-cannot-scrape).

### SnapTrade expires, and that is not a failure

Connections lapse after a few weeks and re-authorising is a browser step —
`scripts/snaptrade_register.py link` again. Between renewals the sync is unattended, and
when the connection goes the run reports it and exits non-zero, so the schedule surfaces
it the same way it surfaces anything else.

Worth knowing rather than discovering: a disabled connection does not error at the API.
SnapTrade keeps serving its last cached balance. StonkSmith skips those accounts loudly
rather than recording a stale number as a fresh one, which is why an expiry shows up as
accounts going missing from a run rather than as a connection error.

---

## Ally was replaced, not scheduled

**The `ally` scraper could never run unattended, and 2.0 removed it.** Settled across
nine live runs, both browsers, both persistence models: Ally refuses a restored session
however it is stored, so every scrape needed a human at the sign-in. Nothing StonkSmith
stores reconstitutes a session Ally will honour, so there was no version of it a future
commit could fix. `docs/live-verification.md` keeps the evidence.

What could be scheduled was `--from-prices`: the units the last signed-in run recorded,
times today's close. The arithmetic stayed exact while the units went stale at the
first deposit, which is the failure that looks like data, and it needed an alert of its
own to say so. [`monarch`](brokers.md#monarch) reads the same account through Monarch's
official connector, with current units and one sign-in, and schedules like SnapTrade.
That is the line in the crontab now. A workspace that ran `ally` keeps an `ally.db`
that is still read until it is moved; see
[*Neither remedy touches what is already on disk*](brokers.md#neither-remedy-touches-what-is-already-on-disk).

---

## A scraper behind bot detection is replaced, not scheduled

Some sign-ins reject a scripted attempt before the form renders, and put 2FA behind that.
A human at a browser is the only way in, by construction. No amount of scheduling changes
that, and the answer is not to try. Since 2.0 StonkSmith ships no browser at all, so a
broker of this kind is now only ever one of your own.

**`fidelity` was the first worked example, and `ally` the second.** It
fronted its login with Akamai Bot Manager and ThreatMetrix; SnapTrade reached the same
accounts through an API with no browser in it, which is exactly what takes an account
from attended to unattended. StonkSmith stopped shipping the broker at 1.0 rather than
keeping a scraper nobody could schedule, and did the same for `ally` at 2.0 once Monarch
reached it.
[*When two brokers can reach the same account*](brokers.md#when-two-brokers-can-reach-the-same-account)
is the procedure for any repeat of it — a broker of your own under
`~/.stonksmith/brokers/` reaching accounts SnapTrade also covers is the same situation.

One thing to get right while switching, because it is the failure that looks like success:
if both the scraper and SnapTrade run, both write, and the `Accounts` tab holds the money
twice. The tab has a total on it, and that total is wrong in the direction that looks
good. Pick one owner, and drop the other from the schedule.

**Dropping it from the schedule is half the job, and the half that does not fix the
total.** The sheet reads every database in the workspace rather than every broker that
ran, so a retired scraper keeps contributing its last values forever — the accounts stay
on the tab, stay in the total, and stop having an `As Of` anyone can defend. A crontab
with no `fidelity` line and a `fidelity.db` still in the workspace double-counts exactly
as much as one that runs it nightly, and removing the broker did not remove that file.
The database has to leave the workspace;
[*Neither remedy touches what is already on
disk*](brokers.md#neither-remedy-touches-what-is-already-on-disk) is the procedure, and
`stonksmithdb stale` is where the leftovers announce themselves.

---

## A worked crontab

Five things this shape respects, all of them consequences of how the tool works rather
than preferences:

- **The broker is a positional subcommand**, so one process runs one broker. There is no
  `--all`. N brokers is N lines.
- **Two runs inside the same UTC second collapse to one snapshot**, because `scraped_at`
  is stamped to the second and is half the snapshot's key. Stagger the entries; do not
  fire them together. TSP in particular is fast enough to matter.
- **The sheet goes last**, after every broker has written, because it renders what the
  databases hold at the moment it runs.
- **`--quiet` on every run**, so cron mails when something broke and stays silent when
  nothing did.
- **`--no-sheet` on every broker run**, because each broker rewrites the whole sheet when
  it finishes and the entry below then rewrites it again. Four of those five rewrites are
  thrown away by the next one, and Sheets has a write quota per minute: spaced out across
  a crontab that is merely waste, but run back to back — which is what the launchd runner
  further down does — Google refuses the last one, the only one that mattered, with
  `[429] Quota exceeded for quota metric 'Write requests'`.

Markets close at 16:00 ET; these run after the close, on weekdays only.

```cron
PATH=/usr/local/bin:/usr/bin:/bin

30 18 * * 1-5  cd ~/StonkSmith && uv run stonksmith tsp -M tsp --no-sheet --quiet
35 18 * * 1-5  cd ~/StonkSmith && uv run stonksmith snaptrade -M snaptrade --no-sheet --quiet
40 18 * * 1-5  cd ~/StonkSmith && uv run stonksmith schwab529plan -M schwab529plan -id 1 --no-sheet --quiet
45 18 * * 1-5  cd ~/StonkSmith && uv run stonksmith monarch -M monarch --no-sheet --quiet
47 18 * * 1-5  cd ~/StonkSmith && uv run stonksmith manual -M manual --no-sheet --quiet
50 18 * * 1-5  cd ~/StonkSmith && uv run stonksmithdb sheet
52 18 * * 1-5  cd ~/StonkSmith && uv run stonksmithdb dividends
55 18 * * 1-5  cd ~/StonkSmith && uv run stonksmithdb stale
56 18 * * 1-5  cd ~/StonkSmith && uv run stonksmithdb backup
57 18 * * 1-5  cd ~/StonkSmith && uv run stonksmithdb wealthfolio --push
58 18 * * 1-5  cd ~/StonkSmith && uv run stonksmithdb alerts
```

**There is no `ally` line: the `monarch` line reads Ally instead.** The `ally` broker
went in 2.0 — see [*Ally was replaced, not scheduled*](#ally-was-replaced-not-scheduled).
Nor is there a `fidelity` line: the broker went at 1.0. A workspace that still has either
database wants the move above rather than an entry here. Neither is an oversight to be corrected by adding a line.

`PATH` is set because cron's is short and `uv` usually is not on it. `cd` because the
project is a `uv` workspace and `uv run` resolves it from the working directory.

**Check that `PATH` actually contains `uv` before trusting a night of it.** The three
directories above are the usual system ones, and uv's own installer does not use any of
them — it puts the binary in `~/.local/bin`. `which uv` says where yours is; add that
directory, written out in full, because cron does not expand `~` or `$HOME` in a `PATH`
assignment and a literal `$HOME/.local/bin` is simply a directory that is not there. A
`PATH` without `uv` on it fails every entry the same way, on the first night.

**And check the `cd`, because `~/StonkSmith` above is a guess.** This file cannot know
where you keep the repository — the author of it does not keep it there — and a `cd` that
fails takes its entry with it, through the `&&`. So a wrong path fails every entry the
same way and on the same first night as a wrong `PATH`, while looking nothing like it in
the mail. From inside the checkout,
`sed -i '' "/^[0-9]/ s|cd ~/StonkSmith|cd $PWD|" scripts/stonksmith.cron` rewrites all
eleven; drop the `''` on GNU sed. The `/^[0-9]/` restricts it to the entries, which are the
only lines beginning with a minute — without it the command also rewrites the comment in
that file which documents the command, and the instruction destroys itself the first time
anybody follows it. Both of these are loud failures rather than quiet ones, which is the
good version of wrong — but neither is worth learning from a week of cron mail.

That same schedule is committed as [`scripts/stonksmith.cron`](../scripts/stonksmith.cron),
commented, so it can be pasted into `crontab -e` rather than retyped. Paste it; do not
run `crontab scripts/stonksmith.cron` unless you mean to replace your whole crontab.

### Before the first night

Every line above is a no-op, or a nightly failure, until its broker is set up. None of
this is new — it is [`brokers.md`](brokers.md) read in the order a crontab needs it —
but a schedule is exactly where a half-finished setup stops being visible, because the
run that would have told you is the one `--quiet` silenced.

- **`tsp`** — `fund`, `units` and `units_as_of` filled in under `[TSP]`, or the run has
  no unit count and values nothing. The four DFAS keys are optional and go in together
  or not at all.
- **`snaptrade`** — `clientid` in config, the consumer key in the keyring, and a linked
  connection. `scripts/snaptrade_register.py status` is the check.
- **`schwab529plan`** — the credential actually stored, and `-id 1` actually being its
  id. `uv run stonksmithdb`, broker `schwab529plan`, then `add creds`.
- **`monarch`** — the account named under `[MONARCH] accounts`, and one `--sign-in` run
  by hand. This is the one that bites: with no account named, or nobody signed in, it
  exits `1`, so an unfinished setup fails every night rather than once.
- **`manual`** — `[MANUAL] accounts` filled in. With none it has nothing to value, and
  without this line a hand-kept account's As Of stops at the last time somebody ran it.
- **the sheet** — the spreadsheet reachable and authorized. It creates its own tabs.

And two standing facts a schedule cannot state for itself. Where one account is
reachable by two brokers — a Schwab-held 529 that `schwab529plan` scrapes and SnapTrade
also reports — `exclude_accounts` has to name it, or the `Accounts` tab holds the money
twice; see [*When two brokers can reach the same
account*](brokers.md#when-two-brokers-can-reach-the-same-account). And a SnapTrade
connection expires every few weeks, which surfaces as accounts quietly going missing
from a run rather than as an error.

### On macOS, cron is the wrong tool for three of these entries

**Everything above assumes a scheduler whose jobs can read the OS keyring. On
macOS a cron job cannot**, and the three entries that need one fail in a way that
does not look like the reason.

`snaptrade` reads its consumer key from the login keychain, `schwab529plan` reads its
stored credential from it, and `monarch` reads its OAuth tokens from it. A cron job runs outside the GUI login
session, and the login keychain is not visible there — so the lookup does not
error, it comes back **empty**. Observed on 2026-08-11, from a cron entry, on a
machine where the same command works by hand:

```text
No SnapTrade consumer key in the OS keyring under 'snaptrade:consumerKey'.
exit 1
```

The key was there. Four interactive syncs the same afternoon prove it. What the
message describes is a keyring that returned nothing, and it cannot tell that
apart from one that was never written — which is why it recommends re-storing a
key that is already stored. Schwab 529's version is worse: an empty secret is
still a secret as far as the login is concerned, so it posts an empty password,
the site rejects it, and the run reports a failed login. Nothing in that points
at the keychain.

The other entries are unaffected. `tsp` has no credential at all, and the
`stonksmithdb` steps read databases — Google's credentials are files
under `~/.config/gspread`, not keychain items. So a Mac running the crontab
above gets four working entries, two failing ones, and a sheet that renders
faithfully from two brokers that did not update.

**The fix is a LaunchAgent, and it is better here for a second reason.**
`launchctl bootstrap gui/$(id -u)` puts the agent in the GUI session, which is
the context that can read the keychain. And `StartCalendarInterval` runs a
missed job on wake, where cron simply skips it — on a laptop that is shut at
18:30, that is the difference between running late and never running.

[`scripts/com.stonksmith.nightly.plist`](../scripts/com.stonksmith.nightly.plist)
is the agent and
[`scripts/stonksmith-nightly.sh`](../scripts/stonksmith-nightly.sh) is what it
runs; both carry their own install notes. Two things follow from being a script
rather than ten crontab lines: the steps run in sequence, so the sheet really
does follow every broker and nothing can collide in the same second, and the
script finds its own checkout instead of naming one. `tests/test_cron_artifact.py`
holds it to the same ten commands in the same order as the crontab.

**Test it without waiting for the evening.** `launchctl kickstart -p
gui/$(id -u)/com.stonksmith.nightly` runs it now, in the context it will really
run in, which is the only test that settles the keychain question — an
approximation of cron's environment from your own terminal still has your
session, and passes where the real thing fails.

### The sheet step reports

`stonksmithdb sheet` runs the one command and exits: `0` when the tabs were rewritten, `1`
when the sheet could not be reached, when a tab refused to be written, or when a broker
database could not be read. That last one is a success that produces a wrong total — the
sheet renders, missing a whole broker's money — so it is reported as a failure rather than
as a good night.

The interactive shell is unchanged; `uv run stonksmithdb` with no arguments still opens
it.

### The dividends step runs here so the brief does not have to

`stonksmithdb dividends` asks a price feed what each held ticker paid per share over the
trailing year and writes the answer to `~/.stonksmith/dividends.json`. It is the only
command in this file that reaches a price feed on purpose, and its placement is the whole
argument for it existing as a separate command at all.

The morning brief's contract is **no login, no browser, no network**. That is what makes
it cheap enough to fire at 06:30 every weekday and what stops it failing in any of the
ways a broker can. A dividend figure the brief had to fetch would trade that away for a
number. So the fetch happens here, beside the scrapes, and the brief reads a file.

**It runs after the brokers**, so it asks about what is actually held tonight rather than
about last night's symbol set. A holding with no public ticker is not asked about at all
— a 401k fund code, a 529 portfolio number and a TSP fund have no quote page, and asking
would earn a 404 per symbol per night forever. The same rule the brief's fund links
follow, and there is exactly one implementation of it.

**A failure here costs a number, not the night.** A symbol it could not fetch keeps the
figure it already had — funds distribute quarterly at most, so yesterday's is still true —
and keeps the date that figure was fetched on rather than being restamped, so the
staleness check can still see a refresh that has stopped working. The run names every
symbol it carried. If there is no cache at all the brief renders and says it has no
dividend figures, rather than printing a `$0.00` that reads like one.

What is stored is **dividends per share, never an income**. A per-share amount is a fact
about the fund and stays true however many units are held; an income figure is that
multiplied by a unit count, and a stored one would be wrong the moment a share was
bought.

### The freshness step is the one that catches silence

Every line above reports when it *breaks*. None of them reports when it stops
happening, and this file opens by saying why that matters: a job that errors every night
gets muted, and a muted job looks exactly like a job that is fine.

The design makes it quieter still. The `Net Worth` series carries an account's last value
forward for thirty days. So a broker can go dark and the totals keep moving, the chart stays smooth, and every entry above exits `0`.

`stonksmithdb stale` is the entry that asks the other question. It reads the databases
and nothing else — no login, no Sheets, no network — and exits `1` when any account's
`As Of` is missing, unreadable, or older than seven days:

```
$ uv run stonksmithdb stale
[*] Freshness in 'default': 16 accounts, nothing older than 2026-08-04 (7 days).
[-] tsp / TSP L 2060: as of 2026-01-31, 192 days old.
[-] 1 of 16 accounts are stale.
```

A day count overrides the window: `stonksmithdb stale 30` for a workspace whose brokers
genuinely report monthly. Zero is legal and means "must have reported today"; a negative
count is refused, because it puts the cutoff in the future and would call this morning's
scrape stale.

**It runs after the sheet**, for the reason the sheet runs last: it reports on what
the databases hold at the moment it runs, and every entry above changes that.

Three things it counts as stale, and the third is the one worth knowing about:

- **No `As Of` at all.** A number with no date attached is a claim about no particular
  day.
- **An `As Of` older than the window.** The ordinary case.
- **An `As Of` nothing could parse.** A parser that stopped matching its source can leave
  text where a date belongs, and text sorts *above* every real date — so the broken
  account would otherwise read as the freshest one you own. The dashboard's staleness
  panel has this hole, because a Sheets `QUERY` compares strings; the check does not.

  This covers dates that merely *look* right as well as obvious rubbish. `2026-13-45` is
  the right shape and is not a day, and comparing it as text puts it above any cutoff —
  so a check that only matched the pattern would call it fresh. A padded ` 2026-08-10 `
  is reported too rather than quietly trimmed: nothing trims it on the tab either, so
  accepting it here would have the panel call that account stale while this called it
  fresh, and the two agreeing is the point.

### The backup step runs after the writes

`stonksmithdb backup` comes after every step that writes a database, so the
archive holds tonight's numbers. It reads each database through a read-only URI,
writes only an archive encrypted to `[BACKUP] recipients`, and prunes by
`keep_daily`, `keep_weekly` and `keep_monthly`. It needs no secret, so it works
the same under cron and under launchd. Until a recipient is set it says nothing
was backed up and exits `0`. It exits `1` when a database could not be read, and
that run does not prune. [`docs/backups.md`](backups.md) has the key handling,
retention and the restore drill. The drill is a monthly job for a person with
the key, not for this agent.

### The Wealthfolio step refreshes the dashboard

`stonksmithdb wealthfolio --push` comes after the backup, so it hands on tonight's
numbers. It rewrites the CSV files under `~/.stonksmith/exports/wealthfolio`, then
saves each account named under `[WEALTHFOLIO] accounts` into a running Wealthfolio
through Wealthfolio's own local MCP server, so the dashboard is current in the
morning with nothing imported by hand. Funds Wealthfolio cannot price itself, such
as TSP's, get tonight's price from StonkSmith in the same step.
[*Pushing every night*](wealthfolio.md#pushing-every-night) has the one-time setup.

- **Wealthfolio closed is not a failure.** It is a desktop app, so on most nights
  the push finds no server, says so, and exits `0`. The files are written
  regardless. Turn on *Start automatically* under Settings, AI agent access, and
  leave the app open if you want every night pushed. A self-hosted Wealthfolio
  named by `[WEALTHFOLIO] url` is the opposite: it is meant to be up, so not
  reaching it exits `1`
  ([*A self-hosted Wealthfolio*](wealthfolio.md#a-self-hosted-wealthfolio)).
- **It reads a token from the keychain**, so on macOS it belongs in the
  LaunchAgent, for the same reason as SnapTrade's consumer key: under cron the
  keychain is not visible, the token comes back empty, and the step fails every
  night saying no token is stored.
- **It fails when an account you named was not pushed**: a symbol Wealthfolio
  does not hold yet, a preview Wealthfolio refused, or a token it rejected. A
  dashboard quietly going stale is the thing this step exists to stop.
- **A failure is an alert, not only an exit status.** The push writes how it went
  to `~/.stonksmith/health.json`, and the alerts step after it posts when it
  failed. A failed push writes no database, so without this every account would
  read fresh in `stale` while the dashboard stood still. See
  [*Health alerts for the steps themselves*](#health-alerts-for-the-steps-themselves).

### The alerts step is the one that reaches a person

`stale` fails the run, and a failed run reaches whoever reads the exit status. On a
laptop running a LaunchAgent that is usually nobody: the log is written and the
night goes on. `stonksmithdb alerts` is the last entry because it is the one that
reaches somebody who is not looking. It reads the same databases, and how the
night's other steps went, and posts one macOS notification when any of five things
is true:

| Rule | Fires when | Configured by |
| --- | --- | --- |
| Portfolio move | the total moved at least `portfolio_move`% between its two latest dates on the `Net Worth` axis | `[ALERTS] portfolio_move`, 3 |
| Position move | one position's **price** moved at least `position_move`% between its two latest snapshots | `[ALERTS] position_move`, 10 |
| Stale account | the same rule as `stale`, over `stale_days` | `[ALERTS] stale_days`, 7 |
| Allocation drift | a targeted class sits more than the band from its target | `[ALLOCATION] targets` and `drift_band` |
| A step failed, or needs you | a broker run or the Wealthfolio push failed the last time it ran, or said a person must sign in or reconnect | `[ALERTS] runs`, on |

A database that would not open is an alert too, and fails the run as it does for
`sheet` and `stale`. An alert firing does not fail the run: firing is the command
working.

**Every rule is an existing answer, read again.** The portfolio move is the brief's
carried series, summed over the accounts present on both dates, so neither a night on
which one broker ran nor an account passing its thirty-day carry reads as a fall; drift
is the brief's own `allocation_breakdown`, and is skipped while a database is unreadable,
because a book missing a broker is not a book that drifted; stale is `stale_accounts`. The
position rule uses price rather than value so a purchase is not reported as the fund
jumping.

**A standing alert is posted once, then held.** An alarm that fires more often than it
has news is the one that gets muted, which is the failure this file opens with. So each
alert has a key, what was posted is recorded per workspace in `~/.stonksmith/alerts.json` (owner-only;
the keys name accounts; written by rename, under a lock so two overlapping runs cannot
both post), and a key still true on a later night stays quiet for
`[ALERTS] repeat_days`, seven by default. A condition that clears is forgotten, so its
return is news and posts again. The printed report lists everything that is true and
marks what was held, so the log is complete even when the banner is not.

**The banner says less than the log, on purpose.** A notification shows on the lock
screen and stays in Notification Center for anybody at the machine. By default it
carries percentages, tickers and class names; dollar amounts and account names, which
can include a beneficiary's name, go only to the printed report.
`[ALERTS] show_details = True` puts them in the banner as well.

**The text never reaches AppleScript as code.** Account names and tickers are text a
broker supplied, and the obvious way to post a notification, `osascript -e 'display
notification "…"'`, splices that text into a string literal, where a quote ends the
literal and whatever follows runs as AppleScript, `do shell script` included. The script
here is fixed and takes the text as `argv`, with no shell between Python and `osascript`.
`tests/test_alerts_post_once_and_say_little.py` posts a name with a quote in it and
checks it arrived as an argument.

#### Health alerts for the steps themselves

The first four rules read the databases, and a database only shows what a step
wrote. Three failures write nothing, and were reported only by the run log,
which on a laptop nobody reads:

- **A Wealthfolio push that failed.** The server was down, the certificate did not
  verify, an account could not be saved. Every account still reads fresh in
  `stale`, and the dashboard stands still.
- **A sign-in that lapsed.** Monarch refusing the refresh token, or a Wealthfolio
  token that was revoked or never stored. The run fails every night until a person
  acts, and nothing but the log says which person action it is.
- **A connection that needs reconnecting while the run still works.** A SnapTrade
  connection disabled, or a Monarch institution flagged for reconnection, while
  another account on the same run syncs. The run exits `0`, and the account shows
  up as stale a week later.

So every broker run (`stonksmith <broker> …`) and every `wealthfolio --push`
writes one line to `~/.stonksmith/health.json` when it finishes: whether it
exited `0`, and what a person has to do, if anything. The alerts step reads it:

| The step's last run | Banner |
| --- | --- |
| Needs a person | *The monarch run needs a sign-in or reconnect* |
| Failed, and needs no person | *The Wealthfolio push failed* |
| Worked | nothing, and a standing alert for it is forgotten |

**A needed person is narrower than a failure.** A site that was down tonight
fails tonight and works tomorrow; a refused token is refused every night until it
is replaced. So only the places that know no later run can work say so: the
Monarch broker when it is not signed in or its refresh is refused, the Monarch
module when a connection needs reconnecting, the SnapTrade module when a
connection is disabled, and the push when its token is missing or refused. The
printed report carries what to do; the banner names the step and never an
account.

**An outcome older than `stale_days` is not reported.** It belongs to a step that
no longer runs, and the accounts it fed are `stale`'s to report. `alerts peek`
shows these alerts like the others, and `[ALERTS] runs = False` turns the rule
off. The file is owner-only and written by rename, like `alerts.json`; one that
will not parse reads as nothing recorded, and a step that cannot write it exits
as it would have.

Two more things worth knowing before the first night:

- **`stonksmithdb alerts test` posts one fixed notification and reads nothing.** Run it
  once by hand, and once through `launchctl kickstart` for the same reason the keychain
  section gives: only the agent's own context can show the agent can post. macOS credits
  `osascript` notifications to Script Editor, so if it says it posted and nothing appears,
  allow notifications for Script Editor in System Settings, Notifications.
- **`stonksmithdb alerts peek` prints what would be posted and records nothing**, so it
  does not use up an alert you wanted to see again.

Off a Mac, or with `notify = none`, it prints and posts nothing. `notify = macos` makes a
missing `osascript` a failure rather than a quiet fallback.

### What the mail will look like

`--quiet` lowers the log level. It does not suppress the progress bar, which is written to
the console rather than through the logger, so a run that worked can still put a line of
bar into cron's output. Redirect stdout per entry if that matters; the exit status is the
part that carries the meaning.

---

## The opening-bell run, and why the close does not move

Everything above is the evening run. `scripts/com.stonksmith.open.plist` adds a second
scrape at **06:35 local**, driving `scripts/stonksmith-open.sh` — ten scrapes a week rather
than five.

**Only SnapTrade carries new information at the open**, and that is worth stating plainly
because three of the four entries look identical to their evening counterparts and are not.
SnapTrade is a live API call returning current positions. TSP, the 529 and `manual` rest on
a published close that does not exist yet at 06:35, so their morning marks repeat
yesterday's numbers under a new timestamp. They report their own `as_of` honestly and
nothing is wrong with them — but reading a morning price into a 06:35 TSP row is the
mistake available here. All four run anyway: a schedule that quietly scrapes a subset is
one somebody later reads as complete.

**The close run stays at 18:30 rather than moving to the 13:00 bell.** On Pacific the
market closes at 13:00 local, so "closing bell" is the obvious slot and it is the wrong
one. TSP publishes the day's share prices in the evening — the whole reason 18:30 was
chosen, recorded at `scripts/stonksmith.cron:120` — so a 13:00 run would write yesterday's
TSP price as today's, every day, with nothing saying so. That is precisely the quiet
wrongness this file exists to prevent, and `tests/test_open_agent.py` refuses a close run
earlier than 17:00.

**No `stonksmithdb stale` in the opening run.** The evening run made that check twelve
hours earlier and nothing can have gone stale since. An alarm that fires more often than it
has news is the one that gets muted, which is the failure this file opens by naming.

---

## The third agent, in the morning

`stonksmithdb brief` runs at 06:30 the next weekday, from its own LaunchAgent —
`scripts/com.stonksmith.morning.plist`, driving `scripts/stonksmith-morning.sh`, installed
exactly like the nightly pair.

It runs **five minutes before** the opening scrape, and the gap is load-bearing rather than
tidy. The brief reads every database in the workspace and the opening run writes them, so
firing them together would have the brief reporting on a workspace caught mid-write — some
brokers updated, some not, and a headline delta assembled across the seam. It would not
error and it would not look wrong. Brief first is also correct on its own terms: a morning
brief reports on last night's close, which is exactly what the databases hold until the
opening run touches them.

The whole weekday, on Pacific:

| Local | Agent | Databases |
| --- | --- | --- |
| 06:30 | `com.stonksmith.morning` | reads |
| 06:35 | `com.stonksmith.open` | writes |
| 18:30 | `com.stonksmith.nightly` | writes |

**Two agents rather than one entry appended to the nightly script**, because they answer
to different clocks. A scrape has to happen after the market closes and after TSP
publishes. A reminder has to happen when somebody is there to read it. Folding the brief
into the 18:30 run would render it twelve hours before anyone opens a laptop, at which
point it is a file rather than a reminder — which is the entire thing it was built to be.

It does not scrape, and that is deliberate rather than a limitation. At half past six the
market is shut, TSP has not published, and Monarch has not synced overnight balances. `brief` reads the databases and nothing else, so it takes about a second
and cannot fail in any of the ways the entries above can.

**`gui/$(id -u)` matters twice over for this one.** The nightly agent needs it to read the
login keychain, as the section above sets out at length. This one needs that too and
additionally has to open a browser, which an agent outside the GUI session has no display
to do. Bootstrapped into a system domain it would write a brief every morning and show it
to nobody — a failure with no error, which is the shape this whole file is about.

It exits `1` when a broker's database would not open, the same escalation `sheet` makes.
It does not exit non-zero for a stale account: `stale` already made that call the previous
evening with an exit status a scheduler can act on, and the brief's job is to put the same
finding in front of a person rather than to page twice about it.

A morning where the brief says *no new scrape since Tuesday* is reporting a failure of the
**nightly** agent, not of itself — read `~/.stonksmith/logs/stonksmith-nightly.log`, not
`stonksmith-morning.log` beside it. And it is worth knowing that such a morning deliberately
does not advance the brief's baseline, so the movement it could not report is still waiting
in the next one rather than lost. [`docs/brief.md`](brief.md) is the record for all of it.

---

## What a scheduled run has, and has not, been observed doing

The honest summary, and it is shorter than the section above deserves.

**`docs/live-verification.md` adds no row for any of this, on purpose.** Scheduling makes
no new claim about a live site — it makes claims about brokers whose rows either already
exist there or were never opened. Adding rows would restate them in a second place and put
the two out of step at the first change.

What that file already says, and what it means here:

- **The `ally` rows were withdrawn at 2.0, with the broker.** Seven were `Yes` and one
  was the finding that retired it: Ally refuses a restored session. Monarch's rows are
  still to be earned by its first live sign-in.
- **TSP's whole unattended path is confirmed live.** The share price download, the DFAS
  pay table's download *and* its parse, the contribution accrual and the database write
  were all run without a human on 2026-08-10, and every one of those rows now reads `Yes`.
  This is the row a crontab can lean on hardest. One thing to carry into it anyway: DFAS
  fingerprints its callers, and that file says plainly that what works today is not a
  guarantee. A refused pay table reports itself and leaves the anchored mark exactly as it
  was — it stalls the accrual rather than corrupting the number — but the way back is
  `--pay-table` with a page saved from a browser, which is a human. A schedule that starts
  mailing about the pay table is asking for that, not for a retry.
- **`snaptrade` and `schwab529plan` were run for real on 2026-08-11, and their place in
  the table above no longer rests on how they are built.** Four SnapTrade runs settled
  the key reaching the API, accounts and balances and positions reaching the database,
  the liability and exclusion skips firing against a real card and a real overlap, and
  nine account rows holding steady while snapshots went 168 → 199. One Schwab 529 run
  settled the form-post login, both parses and the write. What those runs did *not*
  settle is worth carrying into a crontab as much as what they did: neither the
  disabled-connection skip nor the freshness guard has ever had a real case to fire on,
  and both wait on a connection lapsing rather than on anybody running anything.
  The pagination was a third of that kind and is no longer. It was the one that closed
  on an afternoon somebody spent rather than on a condition occurring, and the afternoon
  was 2026-08-18: `--page-size 1` asked the real API for pages small enough to have to
  be followed, the loop made one request per movement, and the twenty-page backstop
  stopped a thirty-seven-movement read at twenty and said so. A schedule installed today
  is one whose transaction reads have been watched take a second request — and watched
  stop.

None of that argues against scheduling them. It argues for reading the first week of cron
mail rather than assuming silence means success — and for knowing that the first lapsed
SnapTrade connection will be the first time that path runs anywhere but in a unit test.
