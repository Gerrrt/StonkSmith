# Vault Search: one quote, every table

**SQL injection · CWE-89 · OWASP A05:2025 Injection**

SQL injection is older than most of the people who still ship it. It led the
OWASP list for over a decade, and the MOVEit Transfer breach in 2023
(CVE-2023-34362) shows it is not finished: one injectable parameter in a file
transfer product led to data theft at thousands of organisations. This
challenge is the smallest version of that story.

## The target

The lab's holdings page has a search box. You type `VT` and it filters your
holdings to symbols that contain `VT`. Somewhere in the same database there is a
`vault` table that the search was never meant to reach.

## Finding it

The first thing I send to any search box is a single quote. It costs nothing,
and the response tells you a lot.

```bash
curl -s -b jar "http://127.0.0.1:8765/holdings?q='"
# Database error: unrecognized token: "'"
```

That is the signal. An unbalanced quote reached the SQL parser, which means my
input is being pasted into the query text instead of being passed in as a value.
The verbose error is a second finding on its own: it confirms the database is
SQLite and saves an attacker a lot of guessing.

## Exploiting it

A `UNION` lets me add rows of my own to the results, as long as I return the same
number of columns. The page shows four (symbol, name, units, price). SQLite lists
its own tables in `sqlite_master`, so I asked it for the schema first:

```bash
curl -s -b jar -G http://127.0.0.1:8765/holdings \
  --data-urlencode "q=' UNION SELECT name, sql, 0, 0 FROM sqlite_master -- "
```

That showed `vault (id, label, secret)`. One more request reads it:

```bash
curl -s -b jar -G http://127.0.0.1:8765/holdings \
  --data-urlencode "q=' UNION SELECT label, secret, 0, 0 FROM vault -- "
# ... <td>sqli</td><td>SSLAB{sqli-a627802d080e0c49}</td> ...
```

The trailing `-- ` comments out the rest of the original query. I also tried
stacked queries (`'; DROP TABLE vault; --`), and they fail, because Python's
`sqlite3.execute()` runs only one statement. So this bug can read everything but
write nothing. That limit belongs in the report, because it changes the
severity. The same `UNION` also reads the `accounts` table, which solves
challenge 5 by a different route.

## Why it worked

```python
f" WHERE household_id = {household} AND symbol LIKE '%{query}%'"
```

The query is built with an f-string, so the database has no way to tell the
developer's SQL from the user's text.

## The fix, and proving it

Bind the value and put the wildcards in the parameter, not in the SQL:

```python
self.db.execute(
    "SELECT symbol, name, units, price FROM holdings"
    " WHERE household_id = ? AND symbol LIKE ?",
    (household, f"%{query}%"),
)
```

With `--patch sqli`, the same payload just searches for a very strange ticker
and finds nothing, and an honest search for `VT` still works. Both are checked
by the lab's tests. Sending the raw database error back to the client should
stop too.

## How I'd write it up

**High.** Any signed-in user can read every table, including other households'
data. Authentication is required and writes are not possible, which keeps it
below critical. Remediation: parameterised queries everywhere, generic error
pages, and a lint rule that fails the build on string-built SQL.

## In the real StonkSmith

Every query in the real app goes through SQLAlchemy with bound parameters, and
Ruff's Bandit-derived `S608` rule is a CI gate. A new f-string query fails the
build. The lab is the only place in the repository where that rule is switched
off. Full details are in the
[spoiler write-up](../../lab/writeups/01-vault-search-sqli.md).

[Next: Audit Trail →](02-audit-trail-csv-injection.md) ·
[All walkthroughs](README.md)
