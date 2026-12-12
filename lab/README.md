# StonkSmith Lab

A deliberately vulnerable copy of StonkSmith's web-facing surface, with five
capture-the-flag challenges. Each one is a bug class that the real StonkSmith
already defends against, so every write-up ends by pointing at where the real
app makes the fix and which test holds it.

> **Do not deploy this.** The lab listens only on a loopback address and refuses
> to start on any other. Every household, account and figure in it is invented
> and created fresh in a private temporary directory on each start. Nothing in
> `src/` imports it, and the release leaves it out (see
> [`tests/test_the_lab_never_ships.py`](../tests/test_the_lab_never_ships.py)).

## Run it

From a clone, with nothing installed beyond Python 3.14:

```bash
uv run python lab/stonksmith_lab.py
# StonkSmith Lab on http://127.0.0.1:8765/
```

Sign in as `demo` / `demo`. Flags look like `SSLAB{sqli-0123456789abcdef}` and
are random on every start, so reading the source tells you how a bug works but
not what its flag is.

To check a fix, start the lab with it switched on and send your exploit again:

```bash
uv run python lab/stonksmith_lab.py --patch sqli        # one fix
uv run python lab/stonksmith_lab.py --patch xss,idor    # several
uv run python lab/stonksmith_lab.py --patch all         # every fix
```

`curl` with a cookie jar is enough for all five. Sign in first:

```bash
curl -s -c jar -d 'username=demo&password=demo' http://127.0.0.1:8765/login
```

## The challenges

The source is in scope, so this is white-box: read
[`stonksmith_lab.py`](stonksmith_lab.py) as you go. Spoilers are in
[`writeups/`](#write-ups), one file per challenge.

| # | Challenge | Class | Where to start |
| --- | --- | --- | --- |
| 1 | **Vault Search** | SQL injection (CWE-89) | `GET /holdings?q=`. The flag is in a table the search was never meant to reach. |
| 2 | **Audit Trail** | CSV formula injection (CWE-1236) | `POST /holdings/note`, `GET /export.csv`, then ask the auditor to open it with `POST /auditor`. |
| 3 | **Report Card** | Path traversal (CWE-22) | `GET /reports?file=`. The lab keeps a `private/flag.txt` beside its `reports/` directory. |
| 4 | **Alias Attack** | Stored XSS (CWE-79) | `POST /alias`, `GET /brief`, then ask an admin to look with `POST /brief/report`. |
| 5 | **Neighbour's Ledger** | IDOR (CWE-639) | `GET /api/accounts/<id>`. Another household uses this server too. |

The auditor and the admin are simulated: no spreadsheet or browser runs. The
auditor flags any cell a spreadsheet would treat as a formula, and the admin
parses the brief the way a browser would and counts script as run unless the
page's Content-Security-Policy would block it. That keeps the lab to the
standard library, and it judges the same thing a real victim's software would.

## The blue team's side

Every request and every security-relevant action goes to an event log, one
JSON record a line, and [`lab_detect.py`](lab_detect.py) raises an alert for
each exploit as it lands:

```bash
uv run python lab/stonksmith_lab.py --log lab-events.jsonl
uv run python lab/lab_detect.py lab-events.jsonl --follow   # second terminal
```

Each challenge has an *attempt* rule, which fires on the attacker's input even
when the fix is on, and a *success* rule, which fires only when data actually
left. Replay the exploits against `--patch all` and the second kind goes quiet.
The same rules are in [`sigma/`](sigma/lab-sqli-001.yml) as Sigma, for a real SIEM.
[`blue-team/`](blue-team/README.md) has a short write-up per challenge: what the
attack leaves in the log, why each rule, what it gets wrong, and what it misses.

## What the tests hold

[`tests/test_the_lab_falls_to_each_exploit_and_not_to_its_fix.py`](../tests/test_the_lab_falls_to_each_exploit_and_not_to_its_fix.py)
sends each write-up's exploit over HTTP and asserts the flag comes back, then
sends the same request to a lab with that fix on and asserts it does not. A
third test makes sure the patched lab still answers the honest version of each
request, so a fix cannot pass by refusing everything.

[`tests/test_the_lab_raises_an_alert_for_each_exploit.py`](../tests/test_the_lab_raises_an_alert_for_each_exploit.py)
replays the same exploits and asserts the exact alerts each one raises, on a
vulnerable lab and a patched one, and that a day of honest use raises none.

## Write-ups

1. [Vault Search: SQL injection](writeups/01-vault-search-sqli.md)
2. [Audit Trail: CSV formula injection](writeups/02-audit-trail-csv-injection.md)
3. [Report Card: path traversal](writeups/03-report-card-path-traversal.md)
4. [Alias Attack: stored XSS](writeups/04-alias-attack-stored-xss.md)
5. [Neighbour's Ledger: IDOR](writeups/05-neighbours-ledger-idor.md)

The same five solves are told as shorter, blog-style posts in
[`docs/ctf-walkthroughs/`](../docs/ctf-walkthroughs/README.md), each with how
the finding would be rated in a report.
