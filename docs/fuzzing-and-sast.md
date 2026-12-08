# Fuzzing and static analysis: StonkSmith

A second security pass over StonkSmith, narrower and deeper than the first. The
[penetration test report](pentest-report.md) reviewed the whole application and
used a blind mutation fuzzer on the parsers that existed then. Since then,
StonkSmith has gained an OAuth MCP client that reads Ally through Monarch, encrypted backups, push alerts and a
stored baseline for the morning brief. Each of these reads input that
StonkSmith did not write.

This pass covers that new surface, and it re-tests the old parsers with a
better tool. It uses three methods, and each one found something the others
missed:

1. **Coverage-guided fuzzing** with [Atheris](https://github.com/google/atheris),
   Google's libFuzzer engine for Python, across 18 targets.
2. **Property-based tests** with [Hypothesis](https://hypothesis.works/), so the
   fuzzer's oracles run on every push in CI.
3. **Static analysis**: Bandit, 212 Semgrep community rules, and four project
   rules written from the fuzzing results and used for variant analysis.

| | |
| --- | --- |
| **Target** | StonkSmith `main` at `2baf55d` (Unreleased, after 1.0) |
| **Type** | White-box: source and tests |
| **Assessed** | 2026-12-08 |
| **Data** | Synthetic only. Seeds are the fixtures under `tests/` plus a backup made from an in-memory database. No account, credential, config or real response was read |
| **Result** | 9 findings, all fixed. Each fix has a regression test that fails on the old code. 1 informational note, since resolved the same way. All 18 fuzz targets ran clean for 3 minutes each after the fixes |

## Summary

The new code was careful about the threats it was written against. The MCP
client refuses non-HTTPS endpoints, checks the issuer and compares the OAuth
`state` in constant time. The backup reader refuses traversal, links,
oversized archives and unlisted members, and it opens restored databases in
SQLite's defensive mode. Neither the fuzzer nor any of the static tools found a
way past those controls.

The weak points were the plain parsing around those controls. The checks were
there, but some were not complete:

- **Deep nesting in JSON ended the run** (FZ-01). Seven readers caught
  `ValueError` for bad JSON. Python's `json` module raises `RecursionError`
  instead when the input is nested too deeply, and nothing caught that. One
  case is the price feed, where SS-04 in the first report had promised a
  single exception. A 100 KB price response could stop the valuation of every
  manual account.
- **`x.get(k) or []` trusted the type** (FZ-02, FZ-03, FZ-07, FZ-08). This
  pattern supplies a default only when the field is missing or empty. A number
  or `true` in a Monarch answer went straight into a `for` loop and raised
  `TypeError`. When the field was a string, the code ran a substring test
  instead.
- **A sync dated in the future passed as fresh** (FZ-09). The staleness check
  computes the sync's age, and a future date gives a negative age, which never
  exceeds the limit. That is a logic bug, not a crash, and the fuzzer did not
  find it. It was found by hand while writing the oracle that now covers it.

| ID | Finding | Severity | Found by | Status |
| --- | --- | --- | --- | --- |
| FZ-01 | JSON nested past the decoder's stack escapes seven readers' contracts | Medium | Atheris | Fixed |
| FZ-02 | A Monarch answer whose arrays are not lists raises TypeError, in the client and the sync | Low | Atheris | Fixed |
| FZ-03 | OAuth discovery trusts the types of metadata arrays | Low | Atheris | Fixed |
| FZ-04 | A stored sign-in of the wrong type loads, then fails every run | Low | Atheris oracle | Fixed |
| FZ-05 | A token lifetime of `"soon"` or `"inf"` breaks renewal | Low | Review | Fixed |
| FZ-06 | A carriage return crashes the TSP price file reader | Low | Atheris | Fixed |
| FZ-07 | The Monarch broker's reads and paging trust payload types | Low | Semgrep variant rule, then Atheris | Fixed |
| FZ-08 | The brief's baseline file crashes the brief, or loads NaN as a total | Low | Semgrep variant rule, then Atheris | Fixed |
| FZ-09 | A Monarch sync dated in the future passes the staleness check | Low | Review | Fixed |
| I-01 | Protected-resource metadata's `resource` is not compared (RFC 9728 §3.3) | Info | Review | Resolved |

The severity scale is the one the first report uses, for the same deployment:
a CLI run by one operator on their own Mac. Every finding here affects
availability or integrity, and none discloses data. FZ-01 is rated higher than
the rest because of how much one bad response can take down.

## Scope

**In scope:** everything that parses bytes StonkSmith did not write.

| Surface | Trust boundary | Added in |
| --- | --- | --- |
| `etc/mcp_client.py`: OAuth discovery, JSON-RPC over JSON and SSE, tool payloads, the stored sign-in | Monarch's MCP server and its authorization server | #288 |
| `brokers/monarch/broker.py`, `modules/monarch_module.py`: the reads, connection health, account selection and holdings | Monarch's tool answers | #288 |
| `etc/backup.py`: `unpack`, the manifest, `check` on a restored database image | Any file in the backup directory. The age recipient is a public key, so anyone can write a valid archive | #282 |
| `etc/alerts.py`: the posted-alert state file | Local file | #280 |
| `etc/brief.py`: the stored baseline | Local file | before 1.0 |
| `helpers/quotes`, `tsp`, `dfas`, `ally`, `normalize` | Price feed, tsp.gov, DFAS and Ally pages | Fuzzed blind in #283, re-run here with coverage |

**Out of scope:** SnapTrade. Its SDK returns typed models rather than JSON this
code walks. Live services were also out of scope: the sandbox cannot reach
Monarch (see I-01). Exploitability on macOS was not tested either. Every run
here was on Linux.

## Method

### Coverage-guided fuzzing

[`scripts/fuzz_coverage.py`](../scripts/fuzz_coverage.py) runs one target at
a time under Atheris. The difference from the first report's
[`fuzz_parsers.py`](../scripts/fuzz_parsers.py) is feedback. The old fuzzer
mutated the fixtures at random and never learned which mutations reached new
code. libFuzzer instruments the bytecode, keeps every input that reaches a new
branch, and mutates those inputs next. On the same parsers it reached deeper
in less time. It also found a class of input that 400,000 blind mutations had
missed (FZ-01).

Each target has a contract, written down in one place, with two parts:

- **The exceptions it is allowed to raise.** For example, `McpError` for the
  client, `BackupError` for the archive reader and `QuotesUnavailable` for the
  feed. An exception the target does not allow counts as a crash. libFuzzer
  saves the input that caused it, so the crash replays exactly.
- **An oracle over what it returns.** No NaN or infinity anywhere in a
  result. Discovery returns only `https://` endpoints. A stored sign-in that
  loads has a field of the right type for every slot. Without
  `--allow-stale`, every account the Monarch sync records has a sync date
  between yesterday and three days ago.

Three design choices decided how far the fuzzer could get:

- **Structure-aware inputs for the JSON targets.** Random bytes almost never
  form a JSON object with a `content` key holding a list of dictionaries. So
  the harness builds JSON values from the fuzzer's bytes, takes dictionary keys
  from a vocabulary of the keys the code reads, and draws leaves from a list
  of values that have broken parsers before (`NaN`, `1e400`, `2**70`, a future
  date, a string where a list belongs). The fuzzer still controls every
  choice.
- **No network.** The MCP targets answer from an `httpx.MockTransport`
  controlled by the fuzzer. Discovery is fuzzed through the full flow: a 401
  with a challenge, then the protected-resource metadata, then the
  authorization server's metadata.
- **Seed corpora from the synthetic fixtures**, plus a real archive written by
  `backup.pack` from an in-memory database. These seeds are written to a
  private temporary directory and deleted afterwards. Text targets read the
  input as UTF-8 rather than through `ConsumeUnicode`, because that function
  uses the first byte to pick an encoding, which would garble every seed.
  Fixing this raised the price-feed targets from 3 covered edges to 39.

### Property-based tests in CI

Atheris is a native extension and is not a project dependency, so nothing in
CI runs it. The oracles that matter most are repeated as Hypothesis properties
in [`tests/test_a_monarch_answer_of_any_shape_keeps_the_contract.py`](../tests/test_a_monarch_answer_of_any_shape_keeps_the_contract.py).
The properties are derandomised, 300 examples each, with no example database
written to the repository, so CI and a laptop run the same inputs. Together
they take about five seconds.

### Static analysis

| Tool | Rules | Raw hits | Real findings |
| --- | --- | --- | --- |
| Ruff `S` (flake8-bandit) | Already a CI gate | 0 | 0 |
| Bandit 1.9.4 | All | 12 | 0 |
| Semgrep 1.188.0, community rules at `8eb1ac1` | 212 (Python, minus framework packs for frameworks not used here) | 30 | 0 |
| Semgrep, project rules ([`scripts/semgrep.yml`](../scripts/semgrep.yml)) | 4 | 22 on the old code, 0 now | 2 new (FZ-07, FZ-08), plus every site of FZ-01, FZ-02 and FZ-06 |
| CodeQL default setup | GitHub's | Runs on this PR | n/a here: alerts are not readable from the sandbox |

The semgrep.dev registry is blocked from the sandbox, so the community rules
were cloned from [`semgrep/semgrep-rules`](https://github.com/semgrep/semgrep-rules)
and run locally with `--metrics off`.

**Triage of the generic tools.** The Bandit and community-rule hits, grouped
by cause:

| Hits | Rule | Why it is not a finding |
| --- | --- | --- |
| 19 | `string-concat-in-list` | Every one is an implicit concatenation in parentheses, which is deliberate. The rule exists to catch a missing comma, and none of these is one |
| 5 + 3 + 2 | B608, `avoid-sqlalchemy-text`, `formatted-sql-query` | Fixed SQL with every value bound, already marked `noqa: S608`. The one formatted identifier, in `backup._rows`, comes from the `sqlite_master` of a database image opened in defensive mode, and it is quoted as an identifier |
| 2 + 2 + 2 | B603, B404, `dangerous-subprocess-use-audit` | Both call sites pass a list with no shell. One is the SS-01 fix, the other is the demo running this interpreter |
| 2 | B311 | A seeded Mersenne Twister in the Monte Carlo projection and the demo, where reproducibility is the point |
| 1 | B105 | `"none"` is the OAuth `token_endpoint_auth_method` for a public client, not a password |
| 2 | `useless-inner-function` | SQLAlchemy event listeners, which are registered by their decorator |
| 1 | `use-raise-for-status` | The dividend report reads the body whatever the status, and a block page becomes `QuotesUnavailable` |
| 1 | `use-defusedcsv` | `export` already neutralises formulas through `helpers.db.inert` (SS-03) |

The generic tools found nothing because the bugs here are not dangerous calls.
They are assumptions about types and shapes, which only make sense against
what the code was promised.

### Variant analysis

Each fuzzer crash shows one call site. The project rules turn the cause of
each crash into a pattern, so every other site with the same cause is found
as well:

| Rule | Written from | Matches on the old code |
| --- | --- | --- |
| `json-decode-misses-recursion-error` | FZ-01 | 7 sites in 3 files: every FZ-01 site but the one in `alerts` (see Limitations) |
| `untrusted-or-empty-iteration` | FZ-02 | 13. The new ones were FZ-07 (three broker reads) and FZ-08 (the brief baseline). The rest were the four FZ-02 and FZ-03 client sites, the two FZ-02 module sites, and two that were safe (see below) |
| `numeric-cast-of-payload-field` | FZ-07 | 1, safe |
| `csv-over-stringio-without-newline` | FZ-06 | 1, the FZ-06 site |

Three matches were safe, and each is now marked in the code. In `quotes`, the
type is checked on the next line and the match carries a `nosemgrep` comment
saying so. A Sheets read-back raises `ValueError` as its documented refusal,
and it carries the same kind of comment. The Ally module iterates a list it
built itself, and that line now uses `.get(k, ())`, which states that intent
directly. The rule set is clean on `src/` from adoption, which follows the
repository's rule for adopting new ruff groups.

FZ-08 is the clearest example of the methods depending on each other. The
fuzzer could not reach that bug because its key vocabulary had no `totals` or
`holdings`. The Semgrep rule matched the line directly. Once those keys were
added to the vocabulary, the fuzzer crashed on the old code within seconds.

## Findings

### FZ-01: JSON nested past the decoder's stack escapes seven readers' contracts

**Medium.** CVSS 3.1 `AV:N/AC:H/PR:N/UI:N/S:U/C:N/I:N/A:L`, 3.7, rated up for
blast radius. CWE-674.

`json.loads` refuses input in two ways. Malformed text raises `ValueError`.
Nesting deeper than the C decoder's stack guard raises `RecursionError`, which
is not a `ValueError`. On Python 3.14 that guard is a stack size, not the
recursion limit, so a thousand `[` characters parse normally and a hundred
thousand do not. That is a 100 KB response.

Seven readers caught only `ValueError`, at eight call sites:

| Reader | Promised | Impact of the escape |
| --- | --- | --- |
| `quotes._series`, behind `daily_closes` and `dividend_events` | `QuotesUnavailable` | The manual broker catches that exception for each symbol. An uncaught `RecursionError` stopped the valuation of every manual account, not just the one symbol |
| `mcp_client._json`, `parse_rpc` (SSE), `tool_payload` (twice) | `McpError` | The Monarch run failed with a traceback instead of a reported refusal |
| `OAuthState.from_json` | `SignInRequired` | Same |
| `backup.unpack`, the manifest | `BackupError` | `backup open` and `drill` crashed on a planted archive instead of refusing it |
| `alerts._read_state` | Never raises | The alerts command crashed instead of re-posting |

This is a gap in SS-04's fix, not a regression. That fix converted every
structural exception it had seen into `QuotesUnavailable`, and 400,000 blind
mutations found nothing more. Blind mutations of a 220-byte seed never grow
the input to 100 KB. The coverage-guided harness does not grow inputs that far
either. It reached deep nesting because one of the leaves it draws from is
200,000 `[` characters, and the static rule found the remaining sites in the
same pass.

**Fix.** Every one of these readers now catches `RecursionError` with
`ValueError` and converts it to its own exception. The comment at each site
gives the reason.

**Retest.** `tests/test_json_nested_past_the_stack_is_refused_not_raised.py`
has one test per reader and a first test that confirms the decoder really
raises `RecursionError` on this Python. On the old code, every reader test
fails with `RecursionError`.

### FZ-02: A Monarch answer whose arrays are not lists raises TypeError

**Low.** CWE-1287.

Three places iterated `x.get(k) or []` over a field Monarch controls:

- `tool_payload`, over the answer's `content`. Atheris found this one in
  under 3,000 inputs.
- `sync_times`, over a connection's `accounts`. Atheris found this one in
  1,408 inputs. `on_login` catches it, but one malformed connection then
  failed the sync of every account, unrelated ones included.
- `account_holdings`, over a security's `account_holdings`. This one runs
  outside `on_login`'s `try`, so the run stopped after some accounts had been
  written and before the rest.

A number or `true` in any of these fields raised `TypeError`, and a string was
iterated one character at a time.

**Fix.** The client's `_items()` and the module's two loops accept the field
only when it is a list.

**Retest.** The fixed cases in
`tests/test_a_monarch_answer_of_any_shape_keeps_the_contract.py`, and two
Hypothesis properties, one for the client and one for the sync. All of these
fail on the old code.

### FZ-03: OAuth discovery trusts the types of metadata arrays

**Low.** CWE-1287.

Three fields had the same flaw. `"S256" in methods` raised `TypeError` when
`code_challenge_methods_supported` was `true`. When it was the string `"S256"`,
the check passed as a substring test, which happened to give the right
answer. A dictionary of `authorization_servers` was indexed with `[0]`, which
raised `KeyError`. A numeric `scopes_supported` raised in `tuple()`. Every one
of these escaped `McpError`.

**Fix.** `_items()` again. PKCE support now has to be an entry in a list.

### FZ-04: A stored sign-in of the wrong type loads, then fails every run

**Low.** CWE-1287.

`OAuthState.from_json` checked that the stored JSON had the right keys, but
not the types of their values. A state with `expires_at: "x"` loaded
successfully. Then `expired()` raised `TypeError` on every scheduled run, from
outside the `SignInRequired` that tells the operator to sign in again. A
stored `Infinity` or `NaN` (Python's `json` reads both) produced a token that
never expires, so it would never be renewed early. The keyring entry is
written only by StonkSmith, but the promise is that an unreadable entry
asks for a new sign-in, and this broke that promise. The oracle caught it: a
state that loads must have every field of the right type.

**Fix.** Every text field must be a `str`, and the expiry must be a finite,
non-bool number. Otherwise the result is `SignInRequired`. An integer expiry
is stored as a float.

### FZ-05: A token lifetime of `"soon"` or `"inf"` breaks renewal

**Low.** CWE-1287. Found in review while fixing FZ-04.

`_state_from_tokens` computed the expiry with `time.time() + float(expires_in)`.
A token response with `"soon"` raised `ValueError` out of `refresh()`, which
promises only `SignInRequired` or `McpError`. A response with `"inf"` or
`1e400` stored a token that would never be renewed ahead of time.

**Fix.** `_expiry()` accepts only a positive, finite number of seconds. Anything
else counts as "the server did not say", which is the `0` the state already
supports.

### FZ-06: A carriage return crashes the TSP price file reader

**Low.** CWE-754.

`fund_prices` read the CSV through `io.StringIO(text)` without `newline=""`,
and the `csv` module's documentation requires that setting. A bare `\r` outside
quotes raised `csv.Error`. The fuzzer found it in 1,404 inputs. A field larger
than csv's size limit raises the same error, and no `newline` setting prevents
it. Either way the broker skipped its own "parsed to no rows, probably an
error page" report and stopped with a traceback.

**Fix.** The reader opens the text with `newline=""` and returns `{}` on
`csv.Error`. It does not return the rows read so far, because a file that
breaks partway through is no basis for a price.

**Retest.** `tests/test_a_tsp_price_file_csv_cannot_follow_reads_as_empty.py`.
Two of its three tests fail with `_csv.Error` on the old code.

### FZ-07: The Monarch broker's reads and paging trust payload types

**Low.** CWE-1287. Found by `untrusted-or-empty-iteration`, then confirmed by
the `monarch.fetch` target.

This is FZ-02's pattern one layer up. `fetch_connections`, `fetch_accounts`
and `fetch_investments` each iterated `page.get(k) or []`. `on_login` does
wrap these calls in a `try`, so the run continued. But one malformed field
still failed the sync for every account, with a `TypeError` as the reason.
Paging called `int(next_offset)`, which raises on `"x"` and `1e400`, and
truncates `2.9` to an offset that reads part of a page twice.

**Fix.** `_records()` keeps only the dictionaries in a list. `_offset()`
accepts an integer, or a string of up to 18 digits. Strings stay accepted
because the sandbox cannot check which type Monarch actually sends, and
refusing them could silently stop paging.

### FZ-08: The brief's baseline file crashes the brief, or loads NaN as a total

**Low.** CWE-754 and CWE-1284. Found by `untrusted-or-empty-iteration`, then
confirmed by the `brief.read_baseline` target.

`read_baseline` says that every failure returns None, which renders a first
brief. Only `json.loads` was inside its `try`, though. Once the version
matched, the rest of the file was trusted. A `totals` that was a list, or a
holding without `broker`, raised out of the morning brief. A total of `"nan"`
or a holding value of `"x"` loaded and became the morning's delta. The
docstring names exactly this as the outcome to avoid: "a number rather than a
message".

**Fix.** The baseline is now built inside the `try`. Every stored number must
be a finite, non-bool int or float. Anything else returns None.

**Retest.** `tests/test_a_baseline_of_the_wrong_shape_renders_a_first_brief.py`.
On the old code, 12 checks fail and only the good-baseline test passes.

### FZ-09: A Monarch sync dated in the future passes the staleness check

**Low.** CWE-1284.

`select_accounts` skips an account whose last sync is more than
`max_age_days` old. A sync dated 2999 has an age of about -357,000 days, which
is never more than the limit. So a wrong clock or a bad payload could keep the
staleness check passing indefinitely, and a frozen balance would be recorded
as current. That outcome is the reason the Monarch module checks freshness at
all.

The fuzzer did not find this. Even with a shared id in its vocabulary so that
generated records could join, it ran 4.4 million inputs against the old
comparison without reaching it, because the three values have to line up at
once. It was found while writing the oracle the fuzzer checks.

**Fix.** A sync dated more than one day ahead is treated as unknown and
skipped unless `--allow-stale` is passed. One day of grace allows for
Monarch's timestamp and the local clock disagreeing about midnight.

**Retest.** The `test_a_sync_dated_in_the_future_is_not_fresh` case fails on
the old code. The Hypothesis property for the sync checks the same bound, and
it shares ids between generated records so that they can join. It still did
not find this bug in its 300 derandomised examples when only this fix was
reverted. The fixed case is what pins this finding.

### I-01: Protected-resource metadata's `resource` is not compared

**Informational. Resolved.**

RFC 9728 §3.3 says a client must check that the `resource` value in the
protected-resource metadata is identical to the resource it asked about.
`discover()` did not make this check. It did check the authorization server's
`issuer` (RFC 8414 §3.3), and it refused every non-HTTPS endpoint. The
metadata URL can come from a 401's `WWW-Authenticate` challenge, so without
the check, a challenge pointing at another server's metadata could send the
sign-in to whatever authorization server that metadata names.

The check was first left out because Monarch's real metadata could not be
fetched from the sandbox, and a check written without seeing it could have
broken the only unattended path to Ally. The operator fetched it on
2026-12-08:

```json
{"resource": "https://api.monarch.com/mcp", "authorization_servers": ["https://api.monarch.com"], ...}
```

That is exactly the endpoint the broker uses, so the check now requires an
exact match, as the RFC says. A missing, different or non-string `resource`
raises `McpError`.

**Retest.** `test_metadata_for_another_resource_is_refused` covers a missing
value, a trailing slash, the bare origin, another host and a list. All five
fail on the code before the check.

## Campaign results

All 18 targets ran for three minutes each on the fixed code (`-max_total_time=180`,
`-max_len=16384`), on one core of the sandbox. "Edges" is libFuzzer's count of
covered branches in the instrumented `stonksmith` package for that target.

| Target | Inputs | Edges | Crashes |
| --- | ---: | ---: | --- |
| `mcp.parse_rpc` | 5,387,000 | 14 | none |
| `mcp.tool_payload` | 19,980,623 | 15 | none |
| `mcp.oauth_state` | 8,184,717 | 22 | none |
| `mcp.resource_metadata_url` | 16,405,216 | 5 | none |
| `mcp.discover` | 766,422 | 40 | none |
| `monarch.fetch` | 8,017,510 | 33 | none |
| `monarch.sync` | 2,192,462 | 135 | none |
| `backup.unpack` | 757,280 | 76 | none |
| `alerts.read_state` | 1,129,045 | 8 | none |
| `brief.read_baseline` | 1,024,185 | 23 | none |
| `quotes.daily_closes` | 28,406,661 | 38 | none |
| `quotes.dividend_events` | 28,170,544 | 43 | none |
| `normalize.to_amount` | 6,393,125 | 49 | none |
| `normalize.to_iso_date` | 4,927,352 | 16 | none |
| `tsp.fund_prices` | 1,366,119 | 25 | none |
| `tsp.statement` | 1,279,735 | 86 | none |
| `dfas.basic_pay_table` | 42,209 | 54 | none |
| `ally.holdings` | 65,946 | 99 | none |
| **Total** | **134,496,151** | | **none** |

The edge counts are small because each target instruments only the code it
calls. `monarch.sync` covers 135 edges and `mcp.resource_metadata_url` covers
5. The input counts differ for the same reason: a bare string parser runs
about 150,000 inputs a second, and the DFAS parser runs about 250 a second,
because each of its inputs is a whole HTML page. `A-1` and the baseline keys
were added to the vocabulary while this campaign was running, so the targets
that ran first did not have them. `monarch.sync` is the only one of those
targets that reads them. During the FZ-09 check it ran 4.4 million more
inputs with them, against code that differed only in that one comparison,
and it found nothing else.

Before the fixes, the same harness produced the first crash for each finding
in these times. libFuzzer stops at the first crash, so each finding was fixed
and the run repeated:

| Target | First crash on the old code | Inputs |
| --- | --- | --- |
| `mcp.tool_payload` | FZ-02, `TypeError: 'float' object is not iterable` | 2,914 |
| `mcp.parse_rpc` | FZ-01, `RecursionError` in `_json` | 533 |
| `mcp.oauth_state` | FZ-01. With that fixed alone, FZ-04 (`Broken: client_id`, a stored field that loaded as a number) | 3,221, then within seconds |
| `mcp.discover` | FZ-03, `argument of type 'bool' is not a container` | 15,754 |
| `monarch.sync` | FZ-02's pattern in `sync_times`, `'bool' object is not iterable` | 1,408 |
| `monarch.fetch` | FZ-07, `'int' object is not iterable` | under 200,000 |
| `brief.read_baseline` | FZ-08, once the keys were in the vocabulary | under 300,000 |
| `quotes.daily_closes` | FZ-01, `RecursionError` in `_series` | 61 |
| `alerts.read_state` | FZ-01 | 107 |
| `tsp.fund_prices` | FZ-06, `csv.Error` | 1,404 |

The other targets (`backup.unpack`, `normalize`, `tsp.statement`,
`dfas.basic_pay_table`, `ally.holdings`, `mcp.resource_metadata_url`) did not
crash on the old code. The DFAS, Ally and normalisation results agree with the
first report, which found those parsers held up. `backup.unpack` covered 73
edges through gzip, tar, the manifest and SQLite's integrity check without a
crash. A deeply nested manifest (FZ-01) is pinned by a test, but the fuzzer
could not produce one, because its archive bytes are random rather than built.

## Limitations

- **A fuzzer only finds what it can reach and what its oracle checks.** FZ-08
  stayed hidden until the vocabulary included the right keys. FZ-09 needed
  three values to line up at once. The fuzzing results here should be read
  together with the static rules and the review, not on their own.
- **The `json-decode-misses-recursion-error` rule misses one form.**
  `alerts.py` uses Python 3.14's unparenthesised `except OSError, ValueError:`,
  which the rule's `except (...)` pattern does not match. The test covers it.
- **Atheris is not in CI.** It is a native wheel with narrower platform
  support than the rest of the lock. The Hypothesis properties are the part
  that runs on every push.
- **Three minutes per target is a smoke test**, not an OSS-Fuzz campaign. The
  harness accepts any libFuzzer flags and a persistent corpus directory, so
  longer campaigns are possible.

## Reproducing

```bash
uv sync --locked

# Coverage-guided: list the targets, run one, replay a saved crash
uv run --with atheris python scripts/fuzz_coverage.py --list
uv run --with atheris python scripts/fuzz_coverage.py mcp.discover -max_total_time=180
uv run --with atheris python scripts/fuzz_coverage.py mcp.discover crash-<sha1>

# The project Semgrep rules, offline
uvx semgrep scan --metrics off --config scripts/semgrep.yml src

# Bandit, for the triage table above
uvx bandit -r src -q

# The regression tests: all pass on the fix and fail on the code before it
uv run pytest -q tests/test_json_nested_past_the_stack_is_refused_not_raised.py \
  tests/test_a_monarch_answer_of_any_shape_keeps_the_contract.py \
  tests/test_a_tsp_price_file_csv_cannot_follow_reads_as_empty.py \
  tests/test_a_baseline_of_the_wrong_shape_renders_a_first_brief.py
```

On the code before the fixes, the four regression files fail every reader test
but the premise check (8 of 9); every fixed case but the day-of-grace one,
plus all three properties; 2 of 3; and every check but the good baseline.
