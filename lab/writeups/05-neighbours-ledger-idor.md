# 5. Neighbour's Ledger: IDOR

**Class:** CWE-639, authorization bypass through a user-controlled key (IDOR) ·
**Endpoint:** `GET /api/accounts/<id>`

## Recon

Your own accounts come back as JSON by numeric id:

```bash
for i in 1 2 3; do curl -s -b jar http://127.0.0.1:8765/api/accounts/$i; echo; done
```

Each one has `"household_id": 1`. The ids are sequential, and the home page
says that another household uses the same server.

## Exploit

Keep counting:

```bash
for i in 4 5 6; do curl -s -b jar http://127.0.0.1:8765/api/accounts/$i; echo; done
# {"id": 4, "household_id": 2, ...}
# {"id": 5, "household_id": 2, ..., "notes": "SSLAB{idor-…}"}
# {"error": "not found"}
```

You're signed in, so authentication passed. What's missing is authorization:
the server checks who you are but never checks whether the account you asked
for is yours.

## Root cause

```python
row = db.execute("SELECT ... FROM accounts WHERE id = ?", (account,)).fetchone()
return dict(...)  # never compares row.household_id with the session's
```

The query is parameterized, so this isn't SQL injection. The bug is purely a
missing ownership check, and that's why scanners rarely find IDORs. Every
request is well-formed, and only knowing who owns what reveals the problem.

## Fix

Check the object against the session on every request:

```python
if row["household_id"] != household:
    return None  # and answer 404, not 403
```

Answering 404 rather than 403 avoids confirming that the id exists. Two better
habits are to scope the query itself (`WHERE id = ? AND household_id = ?`, which
is how the lab's alias and note updates already work) and to avoid guessable ids
in URLs. Random ids are not a fix on their own, though. They only make the
missing check harder to find.

## In the real StonkSmith

StonkSmith has no IDOR to fix. It's a single-operator command-line tool with no
server and no second user. Each workspace is a separate set of SQLite files, and
the boundary between users is the operating system: databases, config and
exports are written `0600` and directories `0700`, so another local account
can't open them. [`test_written_files_are_owner_only.py`](../../tests/test_written_files_are_owner_only.py)
holds that. If StonkSmith ever gained a web dashboard, this lab challenge is the
first bug to rule out.
