# 5. Neighbour's Ledger: detecting IDOR

**Attack:** [red-team write-up](../writeups/05-neighbours-ledger-idor.md) ·
**Rules:** LAB-IDOR-001 (attempt), LAB-IDOR-002 (success), LAB-IDOR-003 (probe)

## What the attack leaves behind

To the access log, an IDOR looks like an honest request. This is the exploit:

```json
{"event": "http.request", "path": "/api/accounts/5", "query": {}, "status": 200, "session": "9949ab0baf6a", "household": 1}
```

and `/api/accounts/1`, the player's own account, looks identical. No
signature can tell them apart, because the difference isn't in the request.
It's in who owns account 5. Only the application knows that, so it writes it
down:

```json
{"event": "account.read", "household": 1, "account": 5, "owner": 2, "outcome": "served"}
```

## The rules

* **LAB-IDOR-001** fires when `owner` is not the signed-in `household`,
  whether the read was served or denied.
* **LAB-IDOR-002** is the same comparison with `outcome: served`: another
  household's data left.
* **LAB-IDOR-003** is the access log's contribution: one session asking for
  five or more different accounts within five minutes. The demo household has
  three, so an honest session stays under. In Sigma it's a `value_count`
  correlation rather than a single-event rule.

The interesting part is that the vulnerable lab logs `owner` too. The code
that knows the owner but never compares it is the bug, and logging that
comparison costs one line. This is how an IDOR gets caught **before** anyone
has written the fix: the telemetry can go in on day one, while the
authorization model is still being argued about.

## Tuning

IDOR-003's threshold should sit just above the largest honest account count.
If households could share an account, IDOR-001 would need to compare against
the account's member list rather than one owner.

## What it misses

* **A patient attacker.** One id an hour never trips IDOR-003. IDOR-001 and
  -002 don't care about pace, which is why the app-level rules carry the weight.
* **Another route to the same data.** The SQL injection in challenge 1 can
  `UNION` the `accounts` table and read the same flag without touching this
  endpoint, so none of these rules fire. LAB-SQLI-003 does.

## When it fires

IDOR-002 is a cross-tenant data exposure. Tell the other household, which in
most places is a legal obligation and not a courtesy. The fix
(`--patch idor`) compares the row's owner with the session and answers 404
rather than 403, so the id's existence isn't confirmed. Scoping the query
itself (`WHERE id = ? AND household_id = ?`) is better still.
