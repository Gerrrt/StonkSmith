# 1. Vault Search: detecting SQL injection

**Attack:** [red-team write-up](../writeups/01-vault-search-sqli.md) ·
**Rules:** LAB-SQLI-001 (attempt), LAB-SQLI-002 (probe), LAB-SQLI-003 (success)

## What the attack leaves behind

The injection rides in the query string, so the access log has it in full:

```json
{"event": "http.request", "path": "/holdings", "query": {"q": "' UNION SELECT label, secret, 0, 0 FROM vault -- "}, "status": 200, "session": "6f72f4fecda5", "household": 1}
```

The search itself logs what came back. One of the five rows is not a holding
of household 1:

```json
{"event": "search", "household": 1, "query": "' UNION SELECT label, secret, 0, 0 FROM vault -- ", "outcome": "ok", "rows": 5, "foreign_rows": 1}
```

The recon step before it, a lone `'`, leaves `"outcome": "error"` with SQLite's
message.

## The rules

* **LAB-SQLI-001** matches SQL syntax in `q`: a quote, `--`, `/*`, `;`,
  `UNION`/`SELECT`, `sqlite_master`, or an `or x=` tautology. A ticker search
  has no reason to contain any of them, which is what makes this rule cheap.
  It fires on the patched lab too, because the attacker still sent it.
* **LAB-SQLI-002** fires on a database error from the search. Errors are the
  injector's compass; a burst of them from one session is recon.
* **LAB-SQLI-003** fires when `foreign_rows` is above zero. The search knows
  which holdings belong to the household, so a row that isn't one of them is
  data from somewhere it should never reach. It cares about the outcome, not the
  payload, so no encoding trick gets past it.

## Tuning

The quote is the noisy one. In this lab the field is a ticker and a quote is
never honest, but on a free-text search (fund names like "Hershey's") it would
be. Tune by route rather than by dropping the pattern: keep it strict where the
field has a known shape. SQLI-003 needs no tuning; it has no honest trigger.

## What it misses

* **Anything the pattern doesn't list.** `UNION/**/SELECT` is caught by `/*`,
  but `UnIoN%0aSeLeCt` after a double decode, or a blind payload like
  `' AND substr(...)='a`, might not be. Signature rules are a floor, not a
  ceiling, and SQLI-003 is there for what gets under it.
* **Blind injection.** A boolean-based attack that never returns foreign rows
  leaves only a pattern of searches whose row count flips between 0 and N.
  That needs a volume rule (many searches from one session), not a signature.
* **The same `UNION` against `accounts`** reaches challenge 5's flag without
  touching `/api/accounts/`. LAB-IDOR-002 stays silent, and SQLI-003 is what
  catches it.

## When it fires

SQLI-001 alone: note the session, watch for SQLI-003. SQLI-003: treat it as a
breach. The `query` field says exactly which table was read, so scope is quick;
revoke the session, then fix the query (bind the parameter, as `--patch sqli`
does) and turn off the verbose database error while you're there.
