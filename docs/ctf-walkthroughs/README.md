# CTF walkthroughs: breaking a deliberately vulnerable StonkSmith

I built a small capture-the-flag lab out of my own portfolio tracker. It is a
copy of StonkSmith's web-facing surface with five bugs put back in, one for
each bug class that the real app already defends against. These five posts walk
through solving each one the way I would on an engagement: find the signal,
prove the impact, explain the root cause, fix it, and prove the fix holds.

Each post is a five-minute read. The step-by-step spoiler write-ups, with every
command, live beside the lab in [`lab/writeups/`](../../lab/writeups/01-vault-search-sqli.md).

| # | Post | Bug class | OWASP Top 10:2025 | What it gets you |
| --- | --- | --- | --- | --- |
| 1 | [Vault Search](01-vault-search-sqli.md) | SQL injection, CWE-89 | A05 Injection | Read any table in the database from a search box |
| 2 | [Audit Trail](02-audit-trail-csv-injection.md) | CSV formula injection, CWE-1236 | A05 Injection | Code running in someone else's spreadsheet |
| 3 | [Report Card](03-report-card-path-traversal.md) | Path traversal, CWE-22 | A01 Broken Access Control | Files the server never meant to serve |
| 4 | [Alias Attack](04-alias-attack-stored-xss.md) | Stored XSS, CWE-79 | A05 Injection | An admin's session, by renaming an account |
| 5 | [Neighbour's Ledger](05-neighbours-ledger-idor.md) | IDOR, CWE-639 | A01 Broken Access Control | Another household's accounts, by counting |

## Why build a lab instead of just solving other people's

Solving a box teaches you to find a bug. Building one teaches you why it exists,
what the fix has to cover, and how to prove that a fix works without breaking the
feature. That last part is what a client pays for, and it is what most CTFs skip.

So the lab has a `--patch` switch for every challenge, and a test suite that
holds both sides. For each challenge, it sends the exploit and expects the flag,
then sends the same exploit to the patched lab and expects nothing. A third test
sends the honest version of each request to the patched lab, so a fix cannot pass
by refusing everything. See
[`test_the_lab_falls_to_each_exploit_and_not_to_its_fix.py`](../../tests/test_the_lab_falls_to_each_exploit_and_not_to_its_fix.py).

## Ground rules

- **It only runs on loopback.** The lab refuses to bind to any address other
  than `127.0.0.1`.
- **Every figure is invented.** The households, accounts and holdings are
  created fresh in a private temporary directory on each start.
- **It never ships.** Nothing in `src/` imports it, and the release build
  leaves it out. [`test_the_lab_never_ships.py`](../../tests/test_the_lab_never_ships.py)
  holds that.
- **Flags change on every start**, so reading the source shows how a bug works
  but not what its flag is.

## Try it yourself

You need a clone and Python 3.14. Nothing else is installed.

```bash
uv run python lab/stonksmith_lab.py
# StonkSmith Lab on http://127.0.0.1:8765/
curl -s -c jar -d 'username=demo&password=demo' http://127.0.0.1:8765/login
```

All five fall to `curl`. The [lab README](../../lab/README.md) has the
challenge list without spoilers.

## How this was made

I chose the five bug classes, designed each challenge around a defence the real
app has, and decided what each fix had to prove. I used Claude Code, an AI
coding agent, for much of the hands-on work, including the lab code, the tests
and the first drafts of these posts. I reviewed and ran every exploit and fix
myself. The wider security work on StonkSmith is told in the
[case study](../security-case-study.md).
