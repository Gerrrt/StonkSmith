# Working on StonkSmith

[`CONTRIBUTING.md`](CONTRIBUTING.md) is the contract — gates, commit shape, test
conventions, and the things that are settled. This file is for what has actually
misled someone while working here.

## The list-valued config options are multi-line, and `grep` reads them wrong

Twenty options in `~/.stonksmith/stonksmith.conf` take **one entry per line**, as
indented continuation lines beneath a bare key:

```ini
[SNAPTRADE]
exclude_accounts =
    Schwab / Beneficiary A 529 Plan
    Fidelity / EXAMPLE ESPP PLAN
```

`configparser` joins those continuations into one value, and the getters split it
with `raw.splitlines()`. So the key line carries nothing, and the entries live on
lines that do not mention the key at all.

**That makes `grep exclude_accounts` actively misleading**, not merely incomplete
— it prints `exclude_accounts =` and stops, which reads as a setting that exists
and is empty. The conclusion "the exclusion is not in place" follows naturally
and is wrong. This has already happened once, against a live workspace, while
deciding whether an account was safe to delete.

Read them through the parser instead, which is the same thing the code does:

```bash
python3 -c "
import configparser, pathlib
c = configparser.ConfigParser()
c.read(pathlib.Path.home() / '.stonksmith/stonksmith.conf')
print(repr(c.get('SNAPTRADE', 'exclude_accounts', fallback='')))"
```

Better still, call the getter in `stonksmith.etc.config`. Each splits the value
on newlines and drops blank lines for you, but they do **not** share a return
type — read the annotation rather than assuming a list:

| Option | Getter | Returns |
| --- | --- | --- |
| `[SNAPTRADE] exclude_accounts` | `get_snaptrade_excluded_accounts()` | `list[str]` |
| `[MONARCH] accounts` | `get_monarch_accounts()` | `list[str]` |
| `[MONARCH] shares_from_balance` | `get_monarch_shares_from_balance()` | `list[str]` |
| `[MONARCH] savings_groups` | `get_monarch_savings_groups()` | `list[str]` |
| `[WEALTHFOLIO] accounts` | `get_wealthfolio_accounts()` | `tuple[dict[str, str], list[str]]` |
| `[WEALTHFOLIO] hand_priced` | `get_wealthfolio_hand_priced()` | `list[str]` |
| `[WEALTHFOLIO] cash` | `get_wealthfolio_cash()` | `list[str]` |
| `[TAX] taxable_accounts` | `get_taxable_accounts()` | `list[str]` |
| `[ACCOUNTS] aliases` | `get_account_aliases()` | `dict[str, str]` |
| `[ACCOUNTS] cost_basis` | `get_account_costs()` | `tuple[dict[str, float], list[str]]` |
| `[ACCOUNTS] colors` | `get_account_colors()` | `tuple[list[tuple[str, str]], list[str]]` |
| `[ALLOCATION] asset_classes` | `get_asset_classes()` | `dict[str, str]` |
| `[ALLOCATION] targets` | `get_allocation_targets()` | `tuple[dict[str, float], list[str]]` |
| `[ALLOCATION] tracks` | `get_index_tracking()` | `dict[str, str]` |
| `[FEES] expense_ratios` | `get_expense_ratios()` | `tuple[dict[str, float], list[str]]` |
| `[MANUAL] accounts` | `get_manual_accounts()` | `tuple[list[ManualHolding], list[str]]` |
| `[MANUAL] contributions` | `get_manual_contributions()` | `tuple[dict[str, ManualContribution], list[str]]` |
| `[RETIREMENT] promotions`, `exclude_accounts` | `get_retirement()` | `tuple[RetirementSettings \| None, list[str]]` |
| `[BACKUP] recipients` | `get_backup()` | `tuple[BackupSettings, list[str]]` |

Only seven of these getters return a plain list. Nine return a pair, and **the
second element is the lines that would not parse** — refusals are returned rather than
raised, so a caller that unpacks only the first half silently discards the
report of what the operator got wrong.

Option and getter names are worth reading off the source rather than guessing.
The aliases setting is `[ACCOUNTS] aliases`, not `[SNAPTRADE] account_aliases`,
and the getter is `get_account_costs()` for an option called `cost_basis` — a
grep for a name that does not exist returns the same silence as a setting that
is genuinely absent, which is how the mistake above compounds.

## The config holds account data, so do not print it wholesale

Not credentials — `get_snaptrade_client_id()` says outright that the client id is
**not** a secret, and the consumer key it pairs with lives in the OS keyring
rather than here.

What the file carries is the portfolio: `[ACCOUNTS] cost_basis` states dollar
figures, `[ACCOUNTS] aliases` and `[SNAPTRADE] exclude_accounts` carry account
and beneficiary names, `[MANUAL] accounts` and `[TSP] units` carry holdings. It
is `-rw-------` for that reason, on the same reasoning as the databases and the
rendered brief.

Note where that lands: it is the same list-valued options the section above sends
you to read. So read one option and print that option — not the section, and
never the file. `test_no_operator_figures.py` exists because these values reached
a public repository once already.

## `0 accounts` in a database is not always a failure

A bundled broker's database is recreated empty by `initialize_db()` on the next
run — it walks every broker `BrokerLoader` discovers, not some subset — so a
bundled broker nobody runs shows `0 accounts` forever and still appears in the
`Refreshed: … from …` source list. `schwab529plan.db` is the standing example:
it ships to everyone and is run only by operators who have a 529.

**`fidelity.db` is the other half, and the two are worth telling apart.** That
broker was removed at 1.0 (and `ally.db` behaves the same way since `ally` went
at 2.0), so `initialize_db()` no longer walks it and the file
is never recreated — but `read_workspace()` globs `*.db`, so an existing one
keeps being read and keeps appearing in the same source list. A database that
comes back is a broker that still ships; one that stays gone once moved is a
broker that does not.

An empty database that *should* have rows is a broker whose run wrote nothing,
which has to stay loud. The two look identical from the outside, so check which
one you are looking at before reporting either. See
[*The database comes back*](docs/brokers.md#the-database-comes-back-and-that-is-not-the-move-failing).
