# Threat model

What StonkSmith has worth taking, who could try, where the trust boundaries
are, and which control answers each threat. [`SECURITY.md`](../SECURITY.md) is
the record of the controls themselves and the risks accepted. This file is the
reasoning that connects them, organised by STRIDE so a gap has somewhere
obvious to show up. The README's [*Security*](../README.md#security) section
summarises both.

Like `SECURITY.md`, every line here is a claim about the code as it stands. A
control that stops being true is a bug in this file.

## What is worth protecting

| Asset | Where it lives | Why it matters |
| --- | --- | --- |
| Brokerage secrets: the Schwab 529 password, the SnapTrade consumer key | OS keyring, under the service `stonksmith` | Account access. SnapTrade's key reads every linked brokerage |
| Signed-in browser sessions | `~/.stonksmith/playwright/`: Chromium profiles, Playwright traces, the saved Ally session | A live session is account access without the password |
| Google refresh token | `~/.config/gspread/authorized_user.json` | Write access to the operator's Sheets |
| The portfolio: balances, holdings, cost basis, transactions, account and beneficiary names | `~/.stonksmith/workspaces/*.db`, `stonksmith.conf`, the brief under `reports/`, the run logs | Financial privacy, and a map for targeting the operator |
| The integrity of the numbers | The same databases, and the sheet | A wrong total that looks right is the failure the whole project is built against |
| The release | PyPI and GitHub releases, built by `.github/workflows/release.yml` | Everyone who installs it runs it |

## Who might try

1. **Another local user on the same machine.** They can't read files that are
   owner-only, but they can read anything world-readable and claim any fixed
   name in a shared directory first.
2. **Malware running as the operator.** It can read everything the operator
   can. It is mostly out of scope (see below), but it explains why secrets sit
   in the keyring rather than in a file.
3. **A network attacker** between StonkSmith and a broker, a price feed or
   Google.
4. **Hostile content inside a broker's page.** Account nicknames and
   transaction descriptions are text that someone else can influence, and
   StonkSmith renders them.
5. **A compromised or malicious dependency**, or a pull request that tries to
   add one.
6. **Someone who gets the laptop**, or its disk, after the fact.

## Trust boundaries

```mermaid
flowchart LR
  subgraph Operator machine
    CLI[stonksmith CLI] --> KR[(OS keyring)]
    CLI --> DB[(workspace .db files, 0600)]
    CLI --> CONF[stonksmith.conf, 0600]
    CLI --> BRIEF[brief .html, 0600]
    CLI -->|exec_module| PLUG[~/.stonksmith/brokers + modules]
    CLI --> PW[Playwright / Chromium profile]
    AGENT[LaunchAgents] --> CLI
  end
  PW -->|HTTPS, scraped DOM| ALLY[Ally]
  CLI -->|HTTPS| SCH[Schwab 529]
  CLI -->|HTTPS, SDK| SNAP[SnapTrade API]
  CLI -->|HTTPS, public data| PUB[Yahoo chart feed, tsp.gov, dfas.mil]
  CLI -->|OAuth, Sheets scope| GS[Google Sheets]
  BRIEF -->|file://| BROWSER[Operator's browser]
```

Everything that crosses an arrow out of the machine is untrusted on the way
back in. Everything under `~/.stonksmith` is trusted, so the controls below are
mostly about keeping it that way.

## STRIDE, by component

Each row names the threat, the control that answers it, and where the control
lives. **Residual** means the threat is reduced but not closed. The reason is
in `SECURITY.md`'s accepted risks.

### Secrets and credentials

| | Threat | Control | Status |
| --- | --- | --- | --- |
| I | A secret read from a database or config file | Secrets live only in the OS keyring. The database holds a `keyring_key` reference (`etc/secrets.py`) | Closed |
| I | A legacy plaintext password left in freed SQLite pages | Migrated on first open, column cleared, then `VACUUM` | Residual: journal, VACUUM temp copy and SSD blocks are not scrubbed |
| I | A secret on screen or in logs | `process_secret()` masks unless audit mode and a reveal count are both set. Network logs are redacted (`endpoint_of()`, `names_a_code()`) | Closed |
| I | A password on the command line (`-p`) | `add creds` plus `-id` is the documented path | Residual, by design: `-p` still exists |
| E | Google token reaches the whole Drive | Sheets scope only. The book is opened by id, with no Drive fallback | Residual: an old token keeps its old grant until it is deleted |

### Files on disk

| | Threat | Control | Status |
| --- | --- | --- | --- |
| I | Another user reads databases, config, captures or traces | `0600` files and `0700` directories, re-applied on every run (`etc/permissions.py`, `etc/tool_setup.py`) | Residual: best-effort on filesystems without POSIX modes |
| T / E | Another user claims a predictable path in `/tmp` first | No managed directory lives outside home. `tests/test_no_predictable_tmp_dir.py` enforces it | Closed |
| I | LaunchAgent logs, which carry balances, are world-readable in `/tmp` | Logs go to `~/.stonksmith/logs`, and the install line chmods it to `0700` before bootstrap. `tests/test_agent_logs_are_not_world_readable.py` enforces it | Closed for new installs. An agent installed earlier keeps writing to `/tmp` until reinstalled |
| I | An `export` lands outside `~/.stonksmith`, where the directory mode does not reach | Created `0600`, and an existing file is narrowed through its descriptor first (`helpers/db.py`) | Closed |
| I | Stolen disk | Out of StonkSmith's reach | Mitigated by full-disk encryption, as `SECURITY.md` recommends |

### Backups

| | Threat | Control | Status |
| --- | --- | --- | --- |
| D | Losing the machine loses every database | `stonksmithdb backup` writes encrypted archives to a configurable directory, with daily, weekly and monthly retention. `backup drill` proves an archive restores | Closed once `[BACKUP] recipients` and an off-machine `directory` are set. Opt-in |
| I | An archive read from a synced folder or a stolen laptop | age to X25519 recipients. The machine holds only the public key. The identity lives off the machine (`docs/backups.md`) | Closed, if the identity is kept where the docs say |
| I | Plaintext left behind while a backup is made, or freed pages carried into it | Snapshot, `VACUUM`, tar and encryption happen in memory, and only ciphertext is written | Closed |
| T / E | A crafted archive writes outside the workspaces (CVE-2007-4559) | Nothing is extracted by tarfile. Names come from a closed set, only regular files are read, sizes are bounded, and a restore writes only new directories (`tests/test_a_hostile_archive_is_refused.py`) | Closed |
| S | A forged archive, made with the public recipient, is restored as yours | Every member must match the manifest's SHA-256, a restore overwrites nothing, and the drill prints live row counts beside the archive's | Residual: age has no sender authentication. Listed in `SECURITY.md` |

### Code that StonkSmith executes

| | Threat | Control | Status |
| --- | --- | --- | --- |
| E | Code planted in `~/.stonksmith/brokers/` or `modules/` runs on the next invocation | Both directories are `0700`, so only the operator can write them. Before executing a plugin, the loaders also refuse any file or directory that is not the operator's or is group- or world-writable (`permissions.unsafe_to_run()`, `tests/test_a_plugin_runs_only_if_only_the_operator_can_write_it.py`). Loading by path is the plugin contract, not an accident | Residual, by design: anything that can write there as the operator already runs as the operator |
| E | A broker's ticker or nickname in a notification is read as an `osascript` option | The body reaches `osascript` as an argument, never as script, and after the fixed title, so getopt has stopped reading options before it (`tests/test_banner_text_never_reaches_osascripts_options.py`) | Closed |
| T | A config value interpreted as code | List options are split by line and parsed field by field. The one structured value uses `ast.literal_eval`, never `eval` | Closed |
| T | Injection into SQL | Every value is a bound parameter. The four f-string statements interpolate only constants, and each carries a `noqa: S608` saying so | Closed, and Ruff `S` keeps it that way |

### Scraped and fetched content

| | Threat | Control | Status |
| --- | --- | --- | --- |
| T | Markup in an account name or description runs in the brief | Every field is escaped (`tests/test_brief_escapes_scraped_text.py`). A Content-Security-Policy with `default-src 'none'` means a missed escape still runs no script, loads no remote resource and posts no form (`tests/test_brief_runs_nothing_even_unescaped.py`) | Closed, two layers |
| T | A formula injected into the sheet | Cells are written RAW, so a leading `=` stays text | Closed |
| T | A formula injected into an `export` CSV | A text cell opening with `=`, `+`, `-`, `@`, tab or CR gets a leading apostrophe. Plain numbers are left alone (`tests/test_an_export_is_owner_only_and_inert_in_a_spreadsheet.py`) | Closed |
| T / D | A malformed feed payload or statement crashes the run, or prices a holding at NaN, infinity or zero | Parsers raise only their documented exception and return no non-finite figure. The seeded fuzzer `scripts/fuzz_parsers.py` checks both, and `tests/test_a_price_feed_cannot_crash_or_poison_a_valuation.py` replays a slice of it. The coverage-guided harness `scripts/fuzz_coverage.py` re-tests them with feedback, and JSON nested past the decoder's stack is refused like any other bad payload (`tests/test_json_nested_past_the_stack_is_refused_not_raised.py`) | Closed for the parsers fuzzed. See `docs/pentest-report.md` and `docs/fuzzing-and-sast.md` |
| T / D | A Monarch MCP answer of the wrong shape crashes the sync part-way, or a sync dated in the future passes as fresh | Every array is used only if it is a list, every page offset only if it is an integer, and a future sync is skipped. Fuzzed under Atheris, with the oracles kept as Hypothesis properties in CI (`tests/test_a_monarch_answer_of_any_shape_keeps_the_contract.py`) | Closed for the shapes fuzzed. See `docs/fuzzing-and-sast.md` |
| S | Monarch's metadata points sign-in at another server | Every discovered endpoint must be HTTPS, the protected-resource metadata must name this resource (RFC 9728 §3.3), and the authorization server's `issuer` must match (RFC 8414 §3.3) | Closed. The protected resource's own `resource` value must match exactly too (RFC 9728 §3.3), checked against Monarch's real metadata. See I-01 in `docs/fuzzing-and-sast.md` |
| T | A spoofed price or a block page parsed as data | HTTPS with certificate verification left on (nothing sets `verify=False`). A block page that parses to no rows is reported, never valued at zero | Closed for network spoofing. A wrong price from a genuine feed is out of scope |
| S / I | Another process on the machine claims Wealthfolio's port while the app is closed, and is handed the token `wealthfolio --push` sends | The port is read only from Wealthfolio's `mcp.lock`, which must be a regular file this user owns and nobody else can write, naming a live process that is this user's. With no such file, no request is made. The client ignores proxy settings and follows no redirect (`tests/test_wealthfolio_push_saves_only_what_it_can_name.py`) | Residual: a lock file left by a crash whose pid has been reused by another of the operator's processes, while something else holds the port |
| T | A push into Wealthfolio drops a position or books it at zero cost | Only assets Wealthfolio already holds in that account are named; an unknown or ambiguous symbol leaves the account unpushed. An unknown cost carries Wealthfolio's stored one. A preview with errors is never committed | Closed |
| S | Ally's bot detection treats StonkSmith as an automated login | The human signs in. StonkSmith attaches over CDP afterwards | Residual: the CDP port is drivable by any local process while it is open |

### Supply chain and release

| | Threat | Control | Status |
| --- | --- | --- | --- |
| T | A moved Action tag runs attacker code in CI | Actions are pinned to commit SHAs. Dependabot updates the pin | Closed |
| T | A dependency with a published advisory is merged | `pip-audit` over every package in `uv.lock`, other platforms included (`scripts/locked_requirements.py`), as a CI gate | Closed for published advisories |
| T | A tampered artifact is installed in CI | `uv sync --locked` verifies every hash in `uv.lock` | Closed |
| E | A pull request's CI gets a write token | The CI job requests `contents: read` only | Closed |
| S / T | A stolen publishing credential | Trusted publishing over OIDC, so there is no stored PyPI token. Release tags are protected | Closed |
| T | A wheel or sdist altered after the build cannot be told from the real one | Each is signed with SLSA build provenance through Sigstore by a job that runs no project code and can do nothing but sign. The publish job verifies that provenance, against this workflow and this tag, before the upload. A CycloneDX SBOM is attested against the same files and attached to the release (`tests/test_release_contract.py`) | Closed for anyone who runs `gh attestation verify` |
| T | A dependency shadows another's import name | `tests/test_dependency_hygiene.py` | Closed |
| T | End users resolve different versions than CI tested | Nothing: the wheel uses open `>=` ranges | Residual, as is ordinary for a library |

## Out of scope

- **Malware running as the operator.** It can read the keyring through the same
  session StonkSmith uses. The scheduled agent keeping keychain access in the
  GUI session is listed in `SECURITY.md` for that reason.
- **A broker's own security**, and whether automating a login is within its
  terms. `SECURITY.md` says so plainly.
- **Correct but wrong data**, such as a feed publishing a bad close. That is a
  data-quality problem, and the brief's `stale` and `as_of` reporting is the
  answer to it.

## Next steps worth doing

[`pentest-report.md`](pentest-report.md) tested this model. Its three
informational items, non-finite numbers in a few config getters, user modules
shadowing bundled ones by name, and two workflow refinements, have since been
resolved, each with a test.

- **Secret scanning in CI.** Nothing scans a pull request for a committed key.
  `test_no_operator_figures.py` covers portfolio figures, not credentials.
- **A tighter Google grant.** `spreadsheets` is account-wide over Sheets, and
  nothing narrower works for a sheet the operator created by hand.
