# StonkSmith Lab: the blue team's side

The [red-team write-ups](../README.md#write-ups) show how each lab challenge falls. These
show how a defender would see it happen. Every challenge has logging behind it,
rules that alert on it, and a short note on what the rules catch, what they get
wrong, and what to do when one fires.

## How it fits together

```text
stonksmith_lab.py ──writes──▶ events.jsonl ──read by──▶ lab_detect.py ──▶ alerts
      (the app)               (one JSON record a line)   (the rules)
                                                          sigma/*.yml (the same rules, portable)
```

Run the lab with a log you keep, and the detector beside it:

```bash
uv run python lab/stonksmith_lab.py --log lab-events.jsonl
uv run python lab/lab_detect.py lab-events.jsonl --follow     # in a second terminal
```

Then work through any write-up. Each exploit prints its alerts as it lands:

```text
… HIGH     LAB-TRAV-001 Path traversal sequence in a report name [household=1 session=d716489d0967] query.file='../private/flag.txt'
… CRITICAL LAB-TRAV-002 A file outside reports/ was served [household=1] resolved='private/flag.txt'
```

`--json` prints one JSON alert a line for a pipeline, `--min-level high` drops
the noise, `--rules` lists every rule, and the command exits `1` when anything
fired, so a script can gate on it.

## Two kinds of record

* **`http.request`** is the access log. Every response gets one: source,
  method, path, decoded query string, status, a hash of the session cookie, the
  household and the user agent. It is what any web server gives you for free,
  and it has a blind spot every defender learns early: **it has no request
  bodies**. Two of the five attacks (the note and the alias) arrive in a POST
  body, so the access log never sees them.
* **Application events** (`search`, `holding.note`, `report.read`,
  `account.alias`, `admin.review`, `auditor.review`, `account.read`,
  `auth.login`) are written by the code that does the work, and they carry what
  only the code knows: which household owns the account that was read, where a
  file name resolved to, whether a search returned rows that were not the
  household's holdings. That is the telemetry that turns "someone sent
  something odd" into "data left".

## Two kinds of rule

Every challenge has both, and the difference is the point of this folder.

| Kind | Fires on | Patched lab | Use |
| --- | --- | --- | --- |
| **attempt** | the attacker's input | still fires | Someone is trying. Worth knowing about even when it failed, because they will try the next thing. |
| **success** | an outcome only a working exploit produces | goes quiet | Data left. This is an incident, not a curiosity. |
| probe | recon that is not yet an attack | either | Context for the two above. |

Start the lab with `--patch all` and replay the exploits: the attempt rules
still fire and every success rule stays silent. A success rule firing on a
patched system is the most useful alert there is, because it means the patch
does not cover what you thought it did.

## The rules

| Rule | Level | Kind | Source | ATT&CK | Write-up |
| --- | --- | --- | --- | --- | --- |
| LAB-SQLI-001 | high | attempt | access log | T1190 | [1](01-vault-search-sqli.md) |
| LAB-SQLI-002 | medium | probe | app | T1190 | [1](01-vault-search-sqli.md) |
| LAB-SQLI-003 | critical | success | app | T1190 | [1](01-vault-search-sqli.md) |
| LAB-CSV-001 | high | attempt | app | T1204.002 | [2](02-audit-trail-csv-injection.md) |
| LAB-CSV-002 | critical | success | app | T1204.002 | [2](02-audit-trail-csv-injection.md) |
| LAB-TRAV-001 | high | attempt | access log | T1190 | [3](03-report-card-path-traversal.md) |
| LAB-TRAV-002 | critical | success | app | T1190 | [3](03-report-card-path-traversal.md) |
| LAB-XSS-001 | high | attempt | app | T1190 | [4](04-alias-attack-stored-xss.md) |
| LAB-XSS-002 | critical | success | app | T1539 | [4](04-alias-attack-stored-xss.md) |
| LAB-IDOR-001 | medium | attempt | app | T1190 | [5](05-neighbours-ledger-idor.md) |
| LAB-IDOR-002 | critical | success | app | T1190 | [5](05-neighbours-ledger-idor.md) |
| LAB-IDOR-003 | medium | probe | access log | T1190 | [5](05-neighbours-ledger-idor.md) |

## Sigma

`lab/sigma/` holds every rule as [Sigma](https://sigmahq.io/), the
vendor-neutral format a SIEM converts into its own query language, one file per
rule named after its id. LAB-IDOR-003 is a Sigma correlation rule
(`value_count` of account paths per session over five minutes). The log source
is `product: stonksmith_lab`, which no backend knows, so converting them for
real means adding a field mapping for wherever the JSON lands.

The Python rules are the ones that run, and the Sigma copies are checked
against them rather than trusted: the test below evaluates each Sigma rule over
every record the exploit runs produce and requires it to fire on exactly the
same records as its Python twin.

## The log is evidence, so it is handled like evidence

* **It cannot be forged from inside.** Every value is a JSON string, so a
  payload with a newline in it stays one record ([CWE-117](https://cwe.mitre.org/data/definitions/117.html)).
  The detector prints evidence through `repr` and cuts it short, so a payload
  cannot fake an alert line or send escape codes to the analyst's terminal.
* **It holds no secrets.** Sessions are logged as the first 12 hex digits of a
  SHA-256 of the cookie: enough to tie one session's requests together, useless
  for replaying it. Flags appear only in responses, never in the log.
* **It is `0600`**, like every file StonkSmith writes.
* **A bad line is skipped, not fatal.** A detector that one malformed record
  can stop is a detector an attacker can stop.

## What the tests hold

[`tests/test_the_lab_raises_an_alert_for_each_exploit.py`](../../tests/test_the_lab_raises_an_alert_for_each_exploit.py)
replays each red-team write-up's exploit (the very same function the
flag-capture test uses) and asserts the exact set of rules that fired: attempt
plus success on a vulnerable lab, attempt alone on a patched one. An ordinary
day of honest traffic, on either, must fire nothing. It also checks the log's
permissions, that no flag or session token reaches it, that a newline cannot
forge a record, and that the Sigma copies agree.

## Write-ups

1. [Vault Search: detecting SQL injection](01-vault-search-sqli.md)
2. [Audit Trail: detecting CSV formula injection](02-audit-trail-csv-injection.md)
3. [Report Card: detecting path traversal](03-report-card-path-traversal.md)
4. [Alias Attack: detecting stored XSS](04-alias-attack-stored-xss.md)
5. [Neighbour's Ledger: detecting IDOR](05-neighbours-ledger-idor.md)
