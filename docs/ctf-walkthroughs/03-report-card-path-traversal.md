# Report Card: the check was there, pointed at the wrong folder

**Path traversal · CWE-22 · OWASP A01:2025 Broken Access Control**

Path traversal is the bug behind some of the most exploited VPN flaws of the last
decade. CVE-2018-13379 in Fortinet's SSL VPN let an unauthenticated attacker
read session files, and with them, plaintext credentials. The version in this
lab is more interesting than a missing check. The developer wrote a containment
check, and it still fails.

## The target

Saved reports are fetched by file name: `GET /reports?file=brief-2026-12.html`.
The challenge says the lab keeps `private/flag.txt` beside its `reports/`
directory.

## Finding it

Any parameter named `file`, `path`, `name` or `template` gets a `../` from me
before anything else. The question is whether the file name can climb out of the
directory it is supposed to stay in.

## Exploiting it

```bash
curl -s -b jar -G http://127.0.0.1:8765/reports \
  --data-urlencode 'file=../private/flag.txt'
# SSLAB{traversal-72c55431c333ac31}
```

One level up worked. Then I tried to go further, to see how far it reached:

```bash
curl -s -b jar -G http://127.0.0.1:8765/reports \
  --data-urlencode 'file=../../../etc/passwd'
# No such report.
```

That refusal is the most useful clue in the challenge. There is a fence, and it
stops some traversals but not others. So the fence exists and is in the wrong
place.

## Why it worked

```python
reports = (self.root / "reports").resolve()
wanted = (reports / name).resolve()
fence = self.root.resolve()  # the bug: should be `reports`
if not wanted.is_relative_to(fence):
    ...
```

The code does the hard part right. It resolves the path before checking it,
which defeats `..`, symlinks and encoded forms. Then it checks the result against
the lab's whole root instead of `reports/`. I see this pattern in real code: a
correct check is called with the wrong argument, and a review that only asks "is
there a check?" passes it.

The same fence is why the lab can't be turned against the machine running it.
`/etc/passwd` sits outside the lab root, and a test holds that.

## The fix, and proving it

Resolve first, then require the result to sit inside the directory the feature
is meant to serve:

```python
if not wanted.is_relative_to(reports) or not wanted.is_file():
    return None
```

Better still, don't accept a path at all. Look the report up by id in a table of
known files. With `--patch traversal` the exploit gets "No such report." and the
real report still loads.

## How I'd write it up

**High.** A signed-in user reads files outside the web root. In this lab the
reach stops at the application directory, which keeps it from critical. In most
real apps that directory holds config files and secrets. Remediation: compare
the resolved path against the intended directory, or replace paths with ids.

## In the real StonkSmith

StonkSmith serves no files over HTTP. Its closest risk is
`stonksmithdb backup restore`, which reads a tar archive whose member names an
attacker could choose. That is Python's `tarfile` traversal bug,
CVE-2007-4559. [`etc/backup.py`](../../src/stonksmith/etc/backup.py) never
calls `extractall`. It checks every member name against three allowed shapes
before reading a byte, and
[`test_a_hostile_archive_is_refused.py`](../../tests/test_a_hostile_archive_is_refused.py)
builds the archives an attacker would and asserts each one is refused. Full
details are in the [spoiler write-up](../../lab/writeups/03-report-card-path-traversal.md).

[← Audit Trail](02-audit-trail-csv-injection.md) ·
[Next: Alias Attack →](04-alias-attack-stored-xss.md) ·
[All walkthroughs](README.md)
