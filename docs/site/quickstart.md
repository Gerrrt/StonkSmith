# Quickstart

## 1. See it before you set anything up

```bash
uv run stonksmith-demo
```

This builds a throwaway home directory, fills it with ninety days of an
invented household's accounts, and runs the morning brief, the freshness check,
the allocation and fee audit, the tax-loss harvest finder and the retirement
projection against it. It points `HOME` at that directory for every step, so it
never reads or writes your own `~/.stonksmith`. The path to the rendered brief
is printed at the end.

## 2. Set up your own

```bash
uv run stonksmithdb
```

The first run creates `~/.stonksmith/`, its databases and a `default`
workspace, and copies the default config to `~/.stonksmith/stonksmith.conf`.
Everything StonkSmith writes stays under that directory, readable by you alone.
Type `exit` to leave the shell.

## 3. Connect your first broker

Pick the broker that reaches your accounts. Each has a section on the
[Brokers](../brokers.md) page saying what it needs:

| Broker | What it reaches | What it needs |
| --- | --- | --- |
| [`snaptrade`](../brokers.md#snaptrade) | Schwab, Fidelity, Vanguard and most other brokerages | A free SnapTrade Personal API key, and one browser step per brokerage every few weeks |
| [`monarch`](../brokers.md#monarch) | Ally Invest, or anything else linked in Monarch Money | A Monarch subscription and one browser sign-in |
| [`schwab529plan`](../brokers.md#schwab-529) | A Schwab 529 plan | A stored username and password |
| [`tsp`](../brokers.md#tsp) | The Thrift Savings Plan | Your unit counts, from a quarterly statement or a config line |
| `manual` | Anything you can see but not scrape | A unit count in the config and a published price; see [the brief](../brief.md#accounts-you-can-see-but-cannot-scrape) |

Then list what the broker can run, and run it:

```bash
uv run stonksmith snaptrade -L
uv run stonksmith snaptrade -M snaptrade
```

A run prints what it did and exits `0` when its data reached the database, `1`
when it did not. [*Exit codes*](../../README.md#exit-codes) has the detail.

## 4. Look at what you have

```bash
uv run stonksmithdb brief     # what changed since the last brief, in your browser
uv run stonksmithdb stale     # has anything quietly stopped updating?
uv run stonksmithdb audit     # the mix across every account, and what it costs
```

## 5. Make it run itself

A worked crontab, and the macOS LaunchAgents that replace it where cron cannot
reach the keychain, are on the [Scheduling](../scheduling.md) page. Once a
nightly run is in place, `stonksmithdb alerts` tells you when something needs
you, and `stonksmithdb backup` keeps an encrypted copy off the machine.

Every command is listed on the [Commands](commands.md) page.
