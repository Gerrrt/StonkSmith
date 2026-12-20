# Threat model

What StonkSmith has worth taking, who could try, where the trust boundaries
are, and which control answers each threat. [`SECURITY.md`](../SECURITY.md) is
the record of the controls themselves and the risks accepted. This file is the
reasoning that connects them, organised by STRIDE so a gap has somewhere
obvious to show up. The README's [*Security*](../README.md#security) section
summarises both.

Like `SECURITY.md`, every line here is a claim about the code as it stands. A
control that stops being true is a bug in this file.

## Scope and method

**Reviewed against:** release 1.1.0, on 2026-12-11. The first version of this
model predates the Monarch connector, the Wealthfolio export and push, the
alerts, the encrypted backups and release signing; each now has its own section
below.

**In scope:** the `stonksmith` and `stonksmithdb` commands, everything they
read and write under the operator's home directory, the scheduled agents that
run them, every network peer they talk to, and the pipeline that builds and
publishes the package.

**Method.**

1. **Decompose.** List the assets, then draw the data flows between the
   operator's machine and each outside party, and mark where trust changes
   (*Trust boundaries*, below).
2. **Enumerate.** Walk each component through STRIDE: Spoofing, Tampering,
   Repudiation, Information disclosure, Denial of service, Elevation of
   privilege. Every threat gets a stable ID (`TM-xx`) so a test, a finding or a
   commit can point at it.
3. **Map to a control and to evidence.** A control counts only if it is in the
   code and, where it can be, pinned by a test named in the row. "Closed" means
   the threat is answered for the attacker described; "Residual" means it is
   reduced and the rest is accepted, with the reason in `SECURITY.md`; "Open"
   means it is a known gap with no control yet.
4. **Rate what is left.** Residual and open threats are scored for likelihood
   and impact on a three-point scale in the *Risk register*, so the next piece
   of work goes to the largest one rather than the most interesting one.
5. **Test the model.** A model nobody attacks is a list of hopes.
   [`pentest-report.md`](pentest-report.md) attacked this one and
   [`fuzzing-and-sast.md`](fuzzing-and-sast.md) re-tested the newer surface.
   Their findings are mapped back to threat IDs in *Validation*.

Threats are also tagged with the closest [MITRE ATT&CK](https://attack.mitre.org/)
technique where one fits, which is the vocabulary a red team would use to plan
against the same assets.

## What is worth protecting

| Asset | Where it lives | Why it matters |
| --- | --- | --- |
| Brokerage secrets: the Schwab 529 password, the SnapTrade consumer key | OS keyring, under the service `stonksmith` | Account access. SnapTrade's key reads every linked brokerage |
| The Monarch sign-in: client id, access token, refresh token | OS keyring, one entry `monarch:oauth` | A refresh token renews itself unattended, so it is long-lived account access to everything Monarch aggregates |
| The Wealthfolio Personal Access Token | OS keyring | Read and write on the operator's Wealthfolio holdings |
| The backup identity (age X25519 private key) | Off the machine, by design (`docs/backups.md`) | The one thing that opens every archive |
| A leftover signed-in browser session, on installs that ran the `ally` scraper before 2.0 | `~/.stonksmith/playwright/`: Chromium profiles, Playwright traces, the saved Ally session. Nothing writes or reads it since 2.0; every run keeps it `0700` and names it until the operator deletes it | A live session is account access without the password, for as long as Ally honours it |
| Google refresh token | `~/.config/gspread/authorized_user.json` | Write access to the operator's Sheets |
| The portfolio: balances, holdings, cost basis, transactions, account and beneficiary names | `~/.stonksmith/workspaces/*.db`, `stonksmith.conf`, the brief under `reports/`, the run logs, `wealthfolio` CSV exports, backup archives | Financial privacy, and a map for targeting the operator |
| The integrity of the numbers | The same databases, the sheet, and Wealthfolio | A wrong total that looks right is the failure the whole project is built against |
| The alert channel | `~/.stonksmith/alerts.json`, `~/.stonksmith/health.json` and macOS notifications | The one path that reaches a person who is not looking. Silenced, every other control degrades to "noticed eventually" |
| The release | PyPI and GitHub releases, built and signed by `.github/workflows/release.yml` | Everyone who installs it runs it |

## Who might try

| # | Adversary | Starting position | What they can do |
| --- | --- | --- | --- |
| A1 | **Another local user** on the same machine | A shell as a different UID | Read anything world-readable, claim any fixed name in a shared directory or a free loopback port first |
| A2 | **Malware running as the operator** | Code execution as the operator's UID | Everything the operator can, including the keyring through the logged-in session. Mostly out of scope (see below); it explains why secrets are in the keyring rather than a file |
| A3 | **A network attacker** | On-path between StonkSmith and a broker, a feed, Google or Monarch | Read and alter traffic that is not authenticated end to end |
| A4 | **Hostile content inside a peer's answer** | Controls text a broker, Monarch or a feed returns: account nicknames, transaction descriptions, symbols, JSON shapes | Get attacker-chosen text into the database, the brief, a notification, a CSV or a parser |
| A5 | **A malicious or compromised dependency**, or a pull request adding one | A package in `uv.lock`, an Action, or a contributor | Run code in CI or on every machine that installs the package |
| A6 | **Someone who gets the laptop**, its disk, or a synced backup folder | Physical or storage access after the fact | Read anything not encrypted at rest |
| A7 | **A malicious authorization server or metadata** | Answers OAuth discovery for the Monarch resource | Point the sign-in, and the refresh token, at a server it controls |

## Trust boundaries

```mermaid
flowchart LR
  subgraph TB1[Operator machine, operator UID]
    CLI[stonksmith / stonksmithdb] --> KR[(OS keyring)]
    CLI --> DB[(workspace .db files, 0600)]
    CLI --> CONF[stonksmith.conf, 0600]
    CLI --> OUT[brief .html, exports, logs, 0600]
    CLI -->|exec_module| PLUG[~/.stonksmith/brokers + modules]
    CLI -->|argv| OSA[osascript notification]
    AGENT[LaunchAgents: nightly, open, morning] --> CLI
    CLI -->|HTTP 127.0.0.1, PAT| WF[Wealthfolio MCP]
    LOCK[Wealthfolio mcp.lock] -.port.-> CLI
  end
  OSA -->|lock screen| SCREEN[Anyone at the machine]
  CLI -->|age ciphertext| BK[(Backup directory, maybe synced)]
  CLI -->|HTTPS| SCH[Schwab 529]
  CLI -->|HTTPS, SDK| SNAP[SnapTrade API]
  CLI -->|HTTPS, OAuth + PKCE, MCP| MON[Monarch MCP]
  CLI -->|HTTPS, public data| PUB[Yahoo chart feed, tsp.gov, dfas.mil]
  CLI -->|OAuth, Sheets scope| GS[Google Sheets]
  OUT -->|file://| BROWSER[Operator's browser]
  subgraph TB6[GitHub Actions]
    CI[ci.yml, contents: read] 
    REL[release.yml: build, attest, publish]
  end
  REL -->|OIDC trusted publishing| PYPI[PyPI]
```

| Boundary | Crosses from, to | What is trusted on the far side |
| --- | --- | --- |
| TB1 | Other local users, to the operator's files and ports | Nothing. Owner-only modes and ownership checks hold the line |
| TB2 | The machine, to brokers, feeds, Monarch and Google | The peer's identity, by TLS. Never the content of its answer |
| TB3 | The machine, to Wealthfolio on loopback | Only a process the operator owns, proven through Wealthfolio's lock file |
| TB4 | The machine, to the screen and Notification Center | Anyone who can see the display. So it gets percentages and tickers, not dollars |
| TB5 | The machine, to the backup directory | Nothing. Only ciphertext crosses, and an archive coming back is hostile input |
| TB6 | A contributor or dependency, to the published release | Only what the locked, hash-verified build made, signed by a job that runs no project code |

Everything that crosses an arrow out of the machine is untrusted on the way
back in. Everything under `~/.stonksmith` is trusted, so the controls below are
mostly about keeping it that way.

## STRIDE, by component

Each row names the threat, the control that answers it, and where the control
lives. **Residual** means the threat is reduced but not closed, and the reason
is in `SECURITY.md`'s accepted risks or in the *Risk register* below.

### Secrets and credentials

| ID | | Threat | Control | Status |
| --- | --- | --- | --- | --- |
| TM-01 | I | A secret read from a database or config file (T1552.001) | Secrets live only in the OS keyring. The database holds a `keyring_key` reference (`etc/secrets.py`) | Closed |
| TM-02 | I | A legacy plaintext password left in freed SQLite pages | Migrated on first open, column cleared, then `VACUUM` | Residual: journal, VACUUM temp copy and SSD blocks are not scrubbed |
| TM-03 | I | A secret on screen or in logs | `process_secret()` masks unless audit mode and a reveal count are both set. Network logs are redacted (`endpoint_of()`, `names_a_code()`) | Closed |
| TM-04 | I | A password on the command line (`-p`) | `add creds` plus `-id` is the documented path | Residual, by design: `-p` still exists |
| TM-05 | E | Google token reaches the whole Drive | Sheets scope only. The book is opened by id, with no Drive fallback | Residual: an old token keeps its old grant until it is deleted |
| TM-06 | I | The keyring read by malware in the operator's session (T1555.001) | None that StonkSmith can give. The scheduled agent runs in the GUI session so that it can reach the keychain | Out of scope (A2). Listed in `SECURITY.md` |

### Monarch connector (OAuth and MCP)

Monarch is reached through its official MCP server, because its terms forbid
any other automated route. A person signs in once in a browser; every scheduled
run after that only refreshes (`etc/mcp_client.py`).

| ID | | Threat | Control | Status |
| --- | --- | --- | --- | --- |
| TM-10 | S | Discovery metadata points the sign-in, and later the refresh token, at another server (A7, T1528) | Every discovered endpoint must be HTTPS. The protected-resource metadata must name exactly this resource (RFC 9728 §3.3), and the authorization server's `issuer` must match where it was fetched from (RFC 8414 §3.3). Checked against Monarch's real metadata | Closed. See I-01 in `docs/fuzzing-and-sast.md` |
| TM-11 | I | A refresh token posted over plain HTTP (A3, T1557) | `require_https()` on the resource, the metadata URL and every endpoint, and again on the stored token endpoint at each refresh (`test_no_token_ever_leaves_over_plain_http`) | Closed |
| TM-12 | S / T | A forged redirect, or a code injected into the callback (CSRF on the redirect) | A random `state` compared in constant time; any other callback path is refused; the listener binds `127.0.0.1` only and takes one request (`test_a_redirect_with_the_wrong_state_is_refused`) | Closed |
| TM-13 | S / I | Another local user claims the callback port and is handed the authorization code (A1) | PKCE with S256: a code is worthless without the verifier, which never leaves the process. If the port is already taken, the bind fails and the sign-in stops with an error | Closed for code theft. Squatting the port only blocks a sign-in |
| TM-14 | E | A stored state for one server sent to another | The stored state carries the resource it was issued for, and the client refuses to send it to any other (`test_a_state_for_another_server_is_not_sent_to_this_one`) | Closed |
| TM-15 | D | A refused refresh opens a browser nobody is watching, or loops | A scheduled run never starts a sign-in. A refused refresh raises `SignInRequired`, and the broker fails with the command that signs in again (`test_a_refused_refresh_asks_for_a_person_not_a_browser`) | Closed |
| TM-16 | T / D | A Monarch answer of the wrong shape crashes the sync part-way, or a sync dated in the future passes as fresh (A4) | Every array is used only if it is a list, every page offset only if it is an integer, and a future sync is skipped. Fuzzed under Atheris, oracles kept as Hypothesis properties in CI (`tests/test_a_monarch_answer_of_any_shape_keeps_the_contract.py`) | Closed for the shapes fuzzed |
| TM-17 | E | The stored refresh token can **write** to Monarch, though StonkSmith only reads (T1550.001) | The broker calls read-only tools by fixed name: three for the account sync, and `GetCashFlow` and `GetNetWorthHistory` for the cash-flow module. `sign_in()` asks for the scopes its caller names, and the broker names `mcp:read` alone; `scopes_supported` is read only to check that scope is on offer, never to widen the request. A token response naming any scope that was not asked for, such as `mcp:write`, is refused before anything is stored (`tests/test_the_monarch_grant_is_read_only.py`) | Closed in code. A token consented before this change keeps its grant until the one re-sign-in that replaces it |

### SnapTrade

| ID | | Threat | Control | Status |
| --- | --- | --- | --- | --- |
| TM-20 | I | The consumer key, which reads every linked brokerage, leaks from a file | Kept in the keyring. Only the client id is in the config, and it is not a secret | Closed |
| TM-21 | E | StonkSmith used to place or change an order | Only `connections` and `account_information` endpoints are called. No trading endpoint appears in the code | Closed for StonkSmith. What the key itself may do is set at SnapTrade |
| TM-22 | T | An expired or broken link read as an empty account | An expired connection is reported as such and is not a failed run (`docs/scheduling.md`) | Closed |

### Files on disk

| ID | | Threat | Control | Status |
| --- | --- | --- | --- | --- |
| TM-30 | I | Another user reads databases, config, captures or traces (A1, T1005) | `0600` files and `0700` directories, re-applied on every run (`etc/permissions.py`, `etc/tool_setup.py`) | Residual: best-effort on filesystems without POSIX modes |
| TM-31 | T / E | Another user claims a predictable path in `/tmp` first | No managed directory lives outside home. `tests/test_no_predictable_tmp_dir.py` enforces it | Closed |
| TM-32 | I | LaunchAgent logs, which carry balances, are world-readable in `/tmp` | Logs go to `~/.stonksmith/logs`, and the install line chmods it to `0700` before bootstrap. `tests/test_agent_logs_are_not_world_readable.py` enforces it | Closed for new installs. An agent installed earlier keeps writing to `/tmp` until reinstalled |
| TM-33 | I | An `export` lands outside `~/.stonksmith`, where the directory mode does not reach | Created `0600`, and an existing file is narrowed through its descriptor first (`helpers/db.py`) | Closed |
| TM-34 | I / T | A `wealthfolio` export directory holds a planted symlink, or an account label carries a path | Files are opened `O_NOFOLLOW` and created `0600` in a `0700` directory. A filename is the label reduced to letters, digits and dashes, and two labels never share one (`tests/test_wealthfolio_export_adds_up_to_the_portfolio.py`) | Closed |
| TM-35 | I | Stolen disk (A6) | Out of StonkSmith's reach | Mitigated by full-disk encryption, as `SECURITY.md` recommends |

### Backups

| ID | | Threat | Control | Status |
| --- | --- | --- | --- | --- |
| TM-40 | D | Losing the machine loses every database | `stonksmithdb backup` writes encrypted archives to a configurable directory, with daily, weekly and monthly retention. `backup drill` proves an archive restores | Closed once `[BACKUP] recipients` and an off-machine `directory` are set. Opt-in |
| TM-41 | I | An archive read from a synced folder or a stolen laptop (A6) | age to X25519 recipients. The machine holds only the public key. The identity lives off the machine (`docs/backups.md`) | Closed, if the identity is kept where the docs say |
| TM-42 | I | Plaintext left behind while a backup is made, or freed pages carried into it | Snapshot, `VACUUM`, tar and encryption happen in memory, and only ciphertext is written | Closed |
| TM-43 | T / E | A crafted archive writes outside the workspaces (CVE-2007-4559) | Nothing is extracted by tarfile. Names come from a closed set, only regular files are read, sizes are bounded, and a restore writes only new directories (`tests/test_a_hostile_archive_is_refused.py`) | Closed |
| TM-44 | S | A forged archive, made with the public recipient, is restored as yours | Every member must match the manifest's SHA-256, a restore overwrites nothing, and the drill prints live row counts beside the archive's | Residual: age has no sender authentication. Listed in `SECURITY.md` |

### Wealthfolio export and push

| ID | | Threat | Control | Status |
| --- | --- | --- | --- | --- |
| TM-50 | S / I | Another process claims Wealthfolio's port while the app is closed, and is handed the token `wealthfolio --push` sends (A1) | The port is read only from Wealthfolio's `mcp.lock`, which must be a regular file this user owns and nobody else can write, naming a live process that is this user's. With no such file, no request is made. The client ignores proxy settings and follows no redirect (`tests/test_wealthfolio_push_saves_only_what_it_can_name.py`) | Residual: a lock file left by a crash whose pid has been reused by another of the operator's processes, while something else holds the port |
| TM-51 | T | A push drops a position or books it at zero cost (T1565.001) | Only tickers Wealthfolio already holds in that account are named; an unknown or ambiguous ticker leaves the account unpushed. A fund that is not a ticker has no listing to get wrong and is created hand-priced. An unknown cost carries Wealthfolio's stored one. A preview with errors is never committed | Closed |
| TM-52 | T | A broker-supplied symbol in a `wealthfolio` CSV is read as a formula if the file is opened in a spreadsheet (A4) | The file is written for Wealthfolio's importer, and an apostrophe would become part of the symbol it imports, so cells are not neutralised the way `export`'s are | Residual, by design. The only free text is `symbol`; every other column is a number, a date or a fixed word |
| TM-53 | E | The PAT can do more than the push needs | The docs ask for three scopes only: Accounts (read), Holdings & value (read), Holdings (write), and a fourth, Market data (write), only when an account holds a fund that is not a ticker. That scope could also rewrite a ticker's price history; the push saves prices only for assets Wealthfolio reports as hand-priced (`tests/test_wealthfolio_dashboard_prices_every_fund_it_holds.py`) | Closed if the token is made as documented |

### Alerts and notifications

| ID | | Threat | Control | Status |
| --- | --- | --- | --- | --- |
| TM-60 | E | A broker's ticker or nickname in a notification is read as an `osascript` option (A4, T1059.002) | The body reaches `osascript` as an argument, never as script, and after the fixed title, so getopt has stopped reading options before it (`tests/test_banner_text_never_reaches_osascripts_options.py`) | Closed. Was SS-01 |
| TM-61 | I | A banner on the lock screen, or kept in Notification Center, shows the portfolio to anyone at the machine | The banner carries percentages, tickers and class names. Dollar amounts and account names go only to the owner-only log (`tests/test_alerts_post_once_and_say_little.py`) | Closed for amounts. Tickers and the direction of a move are visible by design |
| TM-62 | D | A corrupt or hostile `alerts.json` holds every alert forever | An unreadable or wrongly shaped state file reads as nothing posted, so the cost is one repeat banner, never silence | Closed |
| TM-63 | D | Alerts so frequent they get muted | Each alert is posted once, then held for `repeat_days`; a condition that clears and returns is news again | Closed |
| TM-64 | E | `osascript` resolved from a `PATH` entry someone else can write | Resolved with `shutil.which`. A `PATH` the operator set is the operator's | Out of scope (A2) |
| TM-65 | D | A failed Wealthfolio push, or a lapsed sign-in, goes unnoticed because no database shows it | Each scheduled step writes how it went to `health.json`, and `alerts` turns a failure or a needed sign-in into a banner the same night (`tests/test_a_failed_step_reaches_a_person.py`) | Closed |
| TM-66 | D | A corrupt or hostile `health.json` hides a failure, or breaks the alerts run | An unreadable file, or a malformed entry, reads as nothing recorded; a step that cannot write it still exits as it would have. The cost is one night without that alert, and `stale` still backs it | Closed |

### Scheduled runs

| ID | | Threat | Control | Status |
| --- | --- | --- | --- | --- |
| TM-70 | E | A LaunchAgent plist altered to run something else (T1543.001) | It lives in `~/Library/LaunchAgents`, writable only by the operator | Out of scope (A2) |
| TM-71 | D | A source stops answering and nobody notices | `stale` exits non-zero, and the alerts step turns a stale account into a banner, and a failed run or a needed sign-in into one the same night (TM-65) | Closed |
| TM-72 | S | Ally's bot detection treats StonkSmith as an automated login | Retired in 2.0 with the `ally` scraper and the browser layer. Ally is read through Monarch's official connector, and nothing opens a CDP port | Closed by removal |

### Code that StonkSmith executes

| ID | | Threat | Control | Status |
| --- | --- | --- | --- | --- |
| TM-80 | E | Code planted in `~/.stonksmith/brokers/` or `modules/` runs on the next invocation (T1574) | Both directories are `0700`. Before executing a plugin, the loaders also refuse any file or directory that is not the operator's or is group- or world-writable (`permissions.unsafe_to_run()`, `tests/test_a_plugin_runs_only_if_only_the_operator_can_write_it.py`). A bundled broker or module wins a name clash. Loading by path is the plugin contract, not an accident | Residual, by design: anything that can write there as the operator already runs as the operator |
| TM-81 | T | A config value interpreted as code | List options are split by line and parsed field by field. The one structured value uses `ast.literal_eval`, never `eval`. Every numeric getter refuses NaN and infinity through `config.finite()` | Closed |
| TM-82 | T | Injection into SQL | Every value is a bound parameter. The four f-string statements interpolate only constants, and each carries a `noqa: S608` saying so | Closed, and Ruff `S` keeps it that way |

### Scraped and fetched content

| ID | | Threat | Control | Status |
| --- | --- | --- | --- | --- |
| TM-90 | T | Markup in an account name or description runs in the brief (A4) | Every field is escaped (`tests/test_brief_escapes_scraped_text.py`). A Content-Security-Policy with `default-src 'none'` means a missed escape still runs no script, loads no remote resource and posts no form (`tests/test_brief_runs_nothing_even_unescaped.py`) | Closed, two layers |
| TM-91 | T | A formula injected into the sheet | Cells are written RAW, so a leading `=` stays text | Closed |
| TM-92 | T | A formula injected into an `export` CSV | A text cell opening with `=`, `+`, `-`, `@`, tab or CR gets a leading apostrophe. Plain numbers are left alone (`tests/test_an_export_is_owner_only_and_inert_in_a_spreadsheet.py`) | Closed. Was SS-03 |
| TM-93 | T / D | A malformed feed payload or statement crashes the run, or prices a holding at NaN, infinity or zero | Parsers raise only their documented exception and return no non-finite figure. The seeded fuzzer `scripts/fuzz_parsers.py` checks both, and `tests/test_a_price_feed_cannot_crash_or_poison_a_valuation.py` replays a slice of it. The coverage-guided harness `scripts/fuzz_coverage.py` re-tests them with feedback, and JSON nested past the decoder's stack is refused like any other bad payload (`tests/test_json_nested_past_the_stack_is_refused_not_raised.py`) | Closed for the parsers fuzzed |
| TM-94 | T | A spoofed price or a block page parsed as data (A3) | HTTPS with certificate verification left on (nothing sets `verify=False`). A block page that parses to no rows is reported, never valued at zero | Closed for network spoofing. A wrong price from a genuine feed is out of scope |

### Supply chain and release

| ID | | Threat | Control | Status |
| --- | --- | --- | --- | --- |
| TM-100 | T | A moved Action tag runs attacker code in CI (A5, T1195.001) | Actions are pinned to commit SHAs. Dependabot updates the pin | Closed |
| TM-101 | T | A dependency with a published advisory is merged | `pip-audit` over every package in `uv.lock`, other platforms included (`scripts/locked_requirements.py`), as a CI gate | Closed for published advisories |
| TM-102 | T | A tampered artifact is installed in CI | `uv sync --locked` verifies every hash in `uv.lock` | Closed |
| TM-103 | E | A pull request's CI gets a write token, or a checkout leaves one on disk | The CI job requests `contents: read` only, and checkouts do not persist credentials (`tests/test_workflows_leave_no_token_and_release_from_no_cache.py`) | Closed |
| TM-104 | T | A poisoned build cache reaches a release | The release workflow runs with the uv cache off | Closed |
| TM-105 | S / T | A stolen publishing credential | Trusted publishing over OIDC, so there is no stored PyPI token. Release tags are protected and cannot be moved or deleted | Closed |
| TM-106 | T | A wheel or sdist altered after the build cannot be told from the real one (T1195.002) | Each is signed with SLSA build provenance through Sigstore by a job that runs no project code and can do nothing but sign. The publish job verifies that provenance, against this workflow and this tag, before the upload. A CycloneDX SBOM is attested against the same files and attached to the release (`tests/test_release_contract.py`) | Closed for anyone who runs `gh attestation verify` |
| TM-107 | T | A dependency shadows another's import name | `tests/test_dependency_hygiene.py` | Closed |
| TM-108 | T | End users resolve different versions than CI tested | Nothing: the wheel uses open `>=` ranges | Residual, as is ordinary for a library |
| TM-109 | I | A credential committed to the repository | `test_no_operator_figures.py` covers portfolio figures. Nothing scans for keys | **Open.** See *Risk register* |

## Attack trees

Three goals an attacker would actually have, and the cheapest path to each
through the controls above. A leaf marked ✗ is closed; ◐ is residual; ○ is open
or out of scope.

**Goal 1: read the operator's portfolio.**

```text
Read the portfolio
├── From another local account (A1)
│   ├── Read a .db, the config, a log or the brief .............. ✗ TM-30, TM-32
│   ├── Plant a file in /tmp that StonkSmith then uses ........... ✗ TM-31
│   ├── Squat Wealthfolio's port and take the PAT, then read it .. ◐ TM-50
│   └── Look at the screen ....................................... ◐ TM-61 (no amounts)
├── From the network (A3)
│   └── Sit on path to a broker, feed or Monarch ................. ✗ TM-11, TM-94 (TLS)
├── From a stolen laptop or backup folder (A6)
│   ├── Read a backup archive .................................... ✗ TM-41
│   └── Read the disk ............................................ ◐ TM-35 (needs FDE)
└── As the operator (A2) ......................................... ○ out of scope
```

**Goal 2: act on an account, or make a number lie.**

```text
Change money or the record of it
├── Use a stolen token to write
│   ├── Monarch refresh token, if it was granted mcp:write ........ ✗ TM-17
│   ├── Wealthfolio PAT, if made with wider scopes ................ ◐ TM-53
│   └── SnapTrade key, if SnapTrade allows trading on it .......... ◐ TM-21
├── Feed StonkSmith a wrong answer (A4)
│   ├── Malformed or non-finite figures .......................... ✗ TM-93, TM-16
│   ├── A future sync date that passes as fresh .................. ✗ TM-16
│   └── A push that books zero cost .............................. ✗ TM-51
├── Restore a forged backup ...................................... ◐ TM-44
└── Silence the alerts so a wrong number goes unseen ............. ✗ TM-62, TM-63
```

**Goal 3: run code on every machine that installs StonkSmith.**

```text
Ship code to installers
├── Move an Action tag the workflow uses ......................... ✗ TM-100
├── Publish with a stolen PyPI token ............................. ✗ TM-105
├── Swap the wheel after it is built ............................. ✗ TM-106
├── Land a malicious dependency version
│   ├── One with a published advisory ............................ ✗ TM-101
│   └── One with no advisory yet, picked up by an end user ........ ◐ TM-108
└── Commit a stolen credential and use it ........................ ○ TM-109
```

The trees show where the effort should go next. Goal 1 is closed against every
attacker in scope except one who can see the screen or has an unencrypted disk.
Goal 2 has no fully open leaf now that TM-17 is closed, and Goal 3's cheapest is TM-109.

## Risk register

Every threat that is not closed, scored on likelihood (L) and impact (I), each
1 to 3. The score is their product. This is a single-operator tool on a personal
laptop, so likelihood is judged for that setting, not for a shared server.

| ID | Threat | L | I | Score | Treatment |
| --- | --- | --- | --- | --- | --- |
| TM-109 | No secret scanning | 1 | 3 | 3 | **Reduce.** Turn on GitHub secret scanning and push protection, or add a scanner to CI |
| TM-35 | Unencrypted disk | 1 | 3 | 3 | **Transfer** to the OS: FileVault or LUKS, as `SECURITY.md` says |
| TM-50 | Stale `mcp.lock` with a reused pid | 1 | 2 | 2 | **Accept.** Needs a crash, a pid reuse and a listener on the port at once |
| TM-44 | Forged backup restores as an extra workspace | 1 | 2 | 2 | **Accept.** Nothing is overwritten, and the drill shows row counts |
| TM-02 | Legacy plaintext in free disk space | 1 | 2 | 2 | **Accept** with FDE. Affects only databases from before the keyring split |
| TM-05 | Sheets scope is account-wide | 1 | 2 | 2 | **Accept.** Nothing narrower works for a sheet made by hand |
| TM-30 | Modes do nothing on non-POSIX filesystems | 1 | 2 | 2 | **Accept.** Keep `~/.stonksmith` on the system volume |
| TM-108 | Open dependency ranges | 2 | 1 | 2 | **Accept**, as libraries do. Use the lock file for a reproducible install |
| TM-04 | `-p` on the command line | 1 | 2 | 2 | **Accept.** `add creds` plus `-id` is documented |
| TM-61 | Tickers visible on the lock screen | 2 | 1 | 2 | **Accept.** Set `[ALERTS] notify = none` to print only |
| TM-52 | Wealthfolio CSV not formula-neutralised | 1 | 1 | 1 | **Accept.** The file is for the importer, not a spreadsheet |

## Validation

The model has been attacked twice. Each finding below was a gap in a control
this file claimed, and each is now pinned by a test that fails if the fix is
reverted.

| Finding | Threat it broke | Report |
| --- | --- | --- |
| SS-01 Banner text reaches osascript's option parser | TM-60 | [`pentest-report.md`](pentest-report.md) |
| SS-02 `export` writes account history at the umask | TM-33 | [`pentest-report.md`](pentest-report.md) |
| SS-03 CSV formula injection in `export` | TM-92 | [`pentest-report.md`](pentest-report.md) |
| SS-04 Price feed parser escapes its contract and accepts NaN | TM-93 | [`pentest-report.md`](pentest-report.md) |
| SS-05 Scraped figures overflow to infinity; a bad statement date crashes | TM-93 | [`pentest-report.md`](pentest-report.md) |
| SS-06 Plugins execute without an ownership or mode check | TM-80 | [`pentest-report.md`](pentest-report.md) |
| FZ-01 JSON nested past the decoder's stack escapes seven readers | TM-93, TM-62 | [`fuzzing-and-sast.md`](fuzzing-and-sast.md) |
| FZ-02, FZ-07 Monarch answers and paging trust payload types | TM-16 | [`fuzzing-and-sast.md`](fuzzing-and-sast.md) |
| FZ-03 OAuth discovery trusts the types of metadata arrays | TM-10 | [`fuzzing-and-sast.md`](fuzzing-and-sast.md) |
| FZ-04, FZ-05 Stored sign-in and token lifetime break renewal | TM-15 | [`fuzzing-and-sast.md`](fuzzing-and-sast.md) |
| FZ-09 A Monarch sync dated in the future passes as fresh | TM-16 | [`fuzzing-and-sast.md`](fuzzing-and-sast.md) |
| I-01 Protected-resource `resource` not compared | TM-10 | [`fuzzing-and-sast.md`](fuzzing-and-sast.md) |

TM-17 was new in this revision, and is now closed. It was found by re-reading
the sign-in against this model while adding the Monarch section, not by either
report.

## Out of scope

- **Malware running as the operator.** It can read the keyring through the same
  session StonkSmith uses, edit a LaunchAgent, or put a binary on `PATH`. The
  scheduled agent keeping keychain access in the GUI session is listed in
  `SECURITY.md` for that reason.
- **A broker's or Monarch's own security**, and whether automating a login is
  within a broker's terms. `SECURITY.md` says so plainly.
- **Correct but wrong data**, such as a feed publishing a bad close. That is a
  data-quality problem, and the brief's `stale` and `as_of` reporting is the
  answer to it.
- **Wealthfolio itself.** Its database, its MCP server's authentication and its
  importer are its own. This model covers only what StonkSmith sends it.

## When to revisit

This model is reviewed, and the date in *Scope and method* moved, whenever one
of these happens:

- a new broker, network peer or token is added;
- something new is written outside `~/.stonksmith`, or anything new is executed;
- a scheduled agent gains a step;
- the release workflow changes;
- a finding lands that no row here predicted. That is a gap in the model as much
  as in the code.

## Next steps worth doing

In order of the risk register:

- **Secret scanning (TM-109).** Nothing scans a pull request for a committed key.
- **A tighter Google grant (TM-05).** `spreadsheets` is account-wide over Sheets,
  and nothing narrower works for a sheet the operator created by hand.
