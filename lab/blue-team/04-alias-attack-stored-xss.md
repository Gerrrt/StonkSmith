# 4. Alias Attack: detecting stored XSS

**Attack:** [red-team write-up](../writeups/04-alias-attack-stored-xss.md) ·
**Rules:** LAB-XSS-001 (attempt), LAB-XSS-002 (success)

## What the attack leaves behind

Like the CSV note, the alias arrives in a POST body, so the access log shows
only `POST /alias 200`. The alias record has the payload:

```json
{"event": "account.alias", "household": 1, "account": 1, "alias": "<img src=x onerror=alert(1)>", "outcome": "saved"}
```

And the review records whether script ran in the admin's browser:

```json
{"event": "admin.review", "household": 1, "csp": false, "outcome": "ran"}
```

## The rules

* **LAB-XSS-001** matches markup in an alias: a tag opener (`<b`, `</`, `<!`),
  an `on…=` event handler, or a `javascript:` URL. It fires at write time,
  before any victim has looked.
* **LAB-XSS-002** fires when script ran on a reviewer's page. Its ATT&CK
  technique is T1539, Steal Web Session Cookie, because that's what this payload
  does to the admin.

## Tuning

`<b>Mine</b>` trips XSS-001. On a patched lab it's escaped and harmless, but
it's still someone typing HTML into a name field, which is worth a glance and
not worth a page. `Joint <3` does not trip it, because `<` followed by a digit
can't open a tag.

## What it misses

* **The browser.** In the lab, `admin.review` is written by the simulated admin,
  so the server knows what ran. A real server doesn't: script runs in someone
  else's browser and the server never hears about it. The real-world substitute
  is a Content-Security-Policy with `report-to`, which makes the browser report
  every blocked script back to you. That's the honest version of XSS-002, and it
  only reports what it *blocked*, which is one more reason to send the policy.
* **Payloads with no tag at all**, such as text breaking out of an attribute
  (`" autofocus onfocus=…`). `on…=` catches that one; other contexts (inside a
  `<script>` block, a URL) need their own patterns.

## When it fires

XSS-002 means an admin session was exposed. Revoke it, then look for what that
session did afterwards. The fix (`--patch xss`) escapes the alias on output and
sends a CSP that forbids script, which is what StonkSmith's brief does: every
value is escaped, and the page carries a policy with no script source at all.
