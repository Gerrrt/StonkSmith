# 3. Report Card: detecting path traversal

**Attack:** [red-team write-up](../writeups/03-report-card-path-traversal.md) ·
**Rules:** LAB-TRAV-001 (attempt), LAB-TRAV-002 (success)

## What the attack leaves behind

The file name is in the query string:

```json
{"event": "http.request", "path": "/reports", "query": {"file": "../private/flag.txt"}, "status": 200, "session": "d716489d0967", "household": 1}
```

And the reader logs where that name actually landed:

```json
{"event": "report.read", "household": 1, "requested": "../private/flag.txt", "resolved": "private/flag.txt", "in_reports": false, "outcome": "served"}
```

`resolved` is written relative to the lab's own directory, so the log never
carries a path from the host it runs on.

## The rules

* **LAB-TRAV-001** matches a name that tries to leave its directory: `..`, a
  leading `/` or `\`, any backslash, a NUL, or `%2e`/`%2f`/`%5c`/`%00` still
  present after the server's one decode (double encoding).
* **LAB-TRAV-002** fires when a file outside `reports/` was served. It doesn't
  look at the name at all; it looks at where the name resolved. That makes it
  immune to every encoding trick, symlink and path quirk the attempt rule might
  miss, because the operating system has already resolved all of them.

## Tuning

TRAV-001 has almost no honest trigger here: the lab's own links name report
files directly. On a server where users pick from a directory tree, a `/`
inside the name is normal, and the leading-slash and `..` branches carry the
rule.

## What it misses

* **An encoding the pattern doesn't know**, such as overlong UTF-8. TRAV-002
  catches the result anyway.
* **A read that resolves inside `reports/` but shouldn't** (another
  household's report, if reports were per-household). That's an IDOR in a
  traversal's clothing, and needs an ownership field in `report.read`, the way
  challenge 5's record has `owner`.

## When it fires

TRAV-002 tells you exactly which file left in `resolved`. If it's a secret,
rotate it. The fix (`--patch traversal`) fences the resolved path at
`reports/` rather than the lab root. StonkSmith serves no files, but its backup
restore faces the same bug class in tar member names, and refuses any name
outside an allowlist before reading a byte (see the red-team write-up).
