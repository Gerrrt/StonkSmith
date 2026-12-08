# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""Whatever shape Monarch's MCP server answers in, the client and sync hold.

The Monarch broker reads Ally through a server this process does not control,
so every field of every answer is untrusted. Each reader promises one way to
fail: the MCP client raises ``McpError`` (or ``SignInRequired``), and the
module's selection and holdings code, which run outside ``on_login``'s ``try``,
promise not to raise at all -- an exception there ends the run after some
accounts are written and before the rest.

Coverage-guided fuzzing (``scripts/fuzz_coverage.py``; docs/fuzzing-and-sast.md,
findings FZ-02 to FZ-05) found these, each a ``TypeError`` or worse from a
field of the wrong type where ``x or []`` let it through:

* ``tool_payload`` iterating a ``content`` that is a number.
* ``discover`` testing ``"S256" in`` a ``true``, and indexing a dict of
  ``authorization_servers``.
* A stored sign-in with an expiry of ``"x"``: it loaded, then raised from
  ``expired()`` on every scheduled run, outside ``SignInRequired``.
* A token response whose ``expires_in`` is ``"soon"`` (ValueError out of a
  refresh) or ``"inf"`` (a token that is never refreshed early again).
* ``sync_times`` iterating a connection's ``accounts`` that is ``true``: one
  malformed connection failed the sync of every account.
* ``account_holdings`` iterating ``account_holdings`` that is a number.

And one logic finding the oracle caught rather than a crash: a sync dated in
the future has a negative age, which is never "older than max_age_days", so a
payload or a clock saying 2999 passed the staleness check for good.

The fixed cases pin each finding. The Hypothesis properties after them are the
fuzzer's oracles, small and derandomised so CI runs the same inputs every time.
On the code before the fix, every fixed case fails but the day-of-grace one,
and all three properties fail. They are not a substitute for the fixed cases:
the sync property finds the TypeError, but not the future date, which needs
three generated values to agree at once.
"""

import contextlib
import datetime as dt
import json
import math
import unittest
from typing import Any

import httpx
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from stonksmith.brokers.monarch.broker import MonarchBroker
from stonksmith.etc import mcp_client
from stonksmith.etc.mcp_client import McpError, OAuthState, SignInRequired
from stonksmith.modules.monarch_module import (
    account_holdings,
    select_accounts,
    sync_times,
)

NOW = dt.datetime(2026, 12, 8, 12, tzinfo=dt.UTC)
RESOURCE = "https://mcp.example/mcp"

#: The keys the code reads, so generated dictionaries reach past the first get.
KEYS = st.sampled_from(
    [
        "content", "structuredContent", "isError", "type", "text", "result",
        "accounts", "account_id", "last_synced_at", "needs_reconnect", "id",
        "name", "account_holdings", "price", "quantity", "value", "ticker",
        "balance", "institution",
    ]
)  # fmt: skip

#: Any JSON value, including the ones json reads but nothing should store.
JSON = st.recursive(
    st.none()
    | st.booleans()
    | st.integers()
    | st.floats(allow_nan=True, allow_infinity=True)
    | st.text(max_size=12)
    | st.sampled_from(
        ["2026-12-07", "2026-12-08", "2999-01-01T00:00:00Z", "NaN", "1e400"]
    ),
    lambda inner: st.lists(inner, max_size=3) | st.dictionaries(KEYS, inner),
    max_leaves=12,
)

#: Two ids, so that generated records can refer to each other: the sync joins a
#: connection's account_id to an account's id, and random strings never meet.
IDS = st.sampled_from(["A-1", "A-2"])


def shaped(**fields: st.SearchStrategy[Any]) -> st.SearchStrategy[Any]:
    """
    A record with any subset of these fields, or now and then any JSON at all.
    :return: The strategy
    :rtype: st.SearchStrategy[Any]
    """

    return st.fixed_dictionaries({}, optional=fields) | st.dictionaries(KEYS, JSON)


def listed(record: st.SearchStrategy[Any]) -> st.SearchStrategy[Any]:
    """A list of records where the payload has one, or any other JSON value."""

    return st.lists(record, max_size=3) | JSON


TOOL_RESULTS = shaped(
    content=listed(shaped(type=st.just("text") | JSON, text=st.text() | JSON)),
    structuredContent=JSON,
    isError=JSON,
)
CONNECTIONS = st.lists(
    shaped(
        accounts=listed(
            shaped(account_id=IDS | JSON, last_synced_at=JSON, institution=JSON)
        ),
        needs_reconnect=JSON,
        institution_name=JSON,
    ),
    max_size=3,
)
ACCOUNTS = st.lists(
    shaped(id=IDS | JSON, name=st.sampled_from(["Ally", "Other"]) | JSON, balance=JSON),
    max_size=3,
)
INVESTMENTS = st.lists(
    shaped(
        price=JSON,
        ticker=JSON,
        account_holdings=listed(shaped(account_id=IDS, quantity=JSON, value=JSON)),
    ),
    max_size=3,
)

#: Derandomised: the same inputs on every machine, every run, so a failure in
#: CI is a failure on a laptop. No example database written into the tree.
PINNED = settings(
    derandomize=True,
    database=None,
    max_examples=300,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)


def state(**fields: Any) -> str:
    """A stored sign-in with these fields over a good one, as JSON."""

    good: dict[str, Any] = {
        "resource": RESOURCE,
        "client_id": "c",
        "redirect_uri": "http://127.0.0.1:1/callback",
        "token_endpoint": "https://auth.example/token",
        "access_token": "a",
        "refresh_token": "r",
        "expires_at": 0.0,
    }
    return json.dumps({**good, **fields})


def discover_with(protected: Any, metadata: Any) -> mcp_client.AuthServer:
    """Run discovery against a server that answers with these documents."""

    def answer(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(401)

        body: Any = protected if "protected-resource" in request.url.path else metadata
        return httpx.Response(200, content=json.dumps(body).encode())

    with httpx.Client(transport=httpx.MockTransport(answer)) as http:
        return mcp_client.discover(http=http, resource=RESOURCE)


GOOD_METADATA: dict[str, Any] = {
    "issuer": "https://auth.example",
    "authorization_endpoint": "https://auth.example/authorize",
    "token_endpoint": "https://auth.example/token",
    "registration_endpoint": "https://auth.example/register",
    "code_challenge_methods_supported": ["S256"],
}
GOOD_PROTECTED: dict[str, Any] = {
    "resource": RESOURCE,
    "authorization_servers": ["https://auth.example"],
}


class McpClientCases(unittest.TestCase):
    def test_content_that_is_not_a_list_is_mcp_error_not_type_error(self) -> None:
        for content in (1.5, 7, True, "text"):
            with self.subTest(content=content), self.assertRaises(McpError):
                mcp_client.tool_payload(result={"content": content})

    def test_an_error_whose_content_is_a_number_still_reports(self) -> None:
        with self.assertRaisesRegex(McpError, "no detail"):
            mcp_client.tool_payload(result={"isError": True, "content": 3})

    def test_pkce_support_is_a_list_entry_not_a_substring(self) -> None:
        for methods in (True, 5, "S256", {"S256": 1}):
            with self.subTest(methods=methods), self.assertRaises(McpError):
                discover_with(
                    GOOD_PROTECTED,
                    {**GOOD_METADATA, "code_challenge_methods_supported": methods},
                )

        self.assertEqual(
            discover_with(GOOD_PROTECTED, GOOD_METADATA).issuer,
            "https://auth.example",
        )

    def test_authorization_servers_must_be_a_list(self) -> None:
        for servers in ({"https://auth.example": 1}, True, 4):
            with self.subTest(servers=servers), self.assertRaises(McpError):
                discover_with(
                    {**GOOD_PROTECTED, "authorization_servers": servers},
                    GOOD_METADATA,
                )

    def test_metadata_for_another_resource_is_refused(self) -> None:
        # I-01, resolved: RFC 9728 section 3.3, exact match. Monarch's own
        # metadata names exactly the endpoint the broker uses.
        for named in (
            None,
            "https://mcp.example/mcp/",
            "https://mcp.example",
            "https://evil.example/mcp",
            ["https://mcp.example/mcp"],
        ):
            with self.subTest(named=named), self.assertRaises(McpError):
                discover_with({**GOOD_PROTECTED, "resource": named}, GOOD_METADATA)

    def test_scopes_that_are_not_a_list_are_no_scopes(self) -> None:
        server = discover_with({**GOOD_PROTECTED, "scopes_supported": 9}, GOOD_METADATA)

        self.assertEqual(server.scopes, ())

    def test_a_stored_field_of_the_wrong_type_asks_for_a_sign_in(self) -> None:
        for fields in (
            {"expires_at": "x"},
            {"expires_at": True},
            {"expires_at": None},
            {"access_token": 5},
            {"resource": ["https://mcp.example/mcp"]},
        ):
            with self.subTest(fields=fields), self.assertRaises(SignInRequired):
                OAuthState.from_json(state(**fields))

    def test_a_stored_expiry_that_never_comes_asks_for_a_sign_in(self) -> None:
        # json reads Infinity and NaN as numbers; neither is a time.
        for literal in ("Infinity", "NaN", "1e400"):
            text: str = state().replace('"expires_at": 0.0', f'"expires_at": {literal}')

            with self.subTest(literal=literal), self.assertRaises(SignInRequired):
                OAuthState.from_json(text)

    def test_an_integer_expiry_loads_as_a_float(self) -> None:
        loaded = OAuthState.from_json(state(expires_at=1700000000))

        self.assertIsInstance(loaded.expires_at, float)

    def test_a_token_lifetime_is_a_positive_finite_number_or_unknown(self) -> None:
        cases: list[tuple[Any, float]] = [
            (3600, 1000.0 + 3600),
            ("3600", 1000.0 + 3600),
            ("soon", 0.0),
            ("inf", 0.0),
            ("1e400", 0.0),
            ("nan", 0.0),
            (-5, 0.0),
            (0, 0.0),
            (True, 0.0),
            (None, 0.0),
            ([60], 0.0),
        ]

        for lifetime, expected in cases:
            with self.subTest(lifetime=lifetime):
                self.assertEqual(
                    mcp_client._expiry(lifetime=lifetime, now=1000.0), expected
                )


class MonarchSyncCases(unittest.TestCase):
    def test_a_connection_whose_accounts_is_not_a_list_is_skipped(self) -> None:
        good = {"accounts": [{"account_id": "A-1", "last_synced_at": "2026-12-08"}]}

        for accounts in (True, 3, 2.5, "A-1"):
            with self.subTest(accounts=accounts):
                found = sync_times([{"accounts": accounts}, good])

                self.assertEqual(list(found), ["A-1"])

    def test_holdings_that_are_not_a_list_are_none(self) -> None:
        for shares in (True, 3, 2.5, "A-1"):
            with self.subTest(shares=shares):
                self.assertEqual(
                    account_holdings([{"account_holdings": shares}], "A-1"), []
                )

    def test_a_sync_dated_in_the_future_is_not_fresh(self) -> None:
        health = sync_times(
            [{"accounts": [{"account_id": "A-1", "last_synced_at": "2999-01-01"}]}]
        )
        rows, skipped = select_accounts(
            ["Ally"],
            [{"id": "A-1", "name": "Ally"}],
            health,
            now=NOW,
            max_age_days=3,
            allow_stale=False,
        )

        self.assertEqual(rows, [])
        self.assertIn("has not happened yet", skipped[0])

    def test_tomorrow_is_within_the_day_of_grace(self) -> None:
        health = sync_times(
            [{"accounts": [{"account_id": "A-1", "last_synced_at": "2026-12-09"}]}]
        )
        rows, _ = select_accounts(
            ["Ally"],
            [{"id": "A-1", "name": "Ally"}],
            health,
            now=NOW,
            max_age_days=3,
            allow_stale=False,
        )

        self.assertEqual(len(rows), 1)


class Scripted:
    """An MCP client that answers each tool call with the next payload."""

    def __init__(self, *payloads: Any) -> None:
        self.payloads: list[Any] = list(payloads)
        self.offsets: list[Any] = []

    def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        del name
        self.offsets.append(arguments.get("offset"))
        return self.payloads.pop(0) if self.payloads else {}


def broker(*payloads: Any) -> MonarchBroker:
    found = MonarchBroker()
    found.client = Scripted(*payloads)
    return found


class MonarchBrokerCases(unittest.TestCase):
    """FZ-07: the same ``or []`` and an ``int()`` of the page offset, one layer
    up, found by the Semgrep rule written from FZ-02 and then by the fuzzer."""

    def test_a_list_field_that_is_not_a_list_reads_as_empty(self) -> None:
        for bad in (3, True, 2.5, "x", {"a": 1}):
            with self.subTest(bad=bad):
                self.assertEqual(broker({"connections": bad}).fetch_connections(), [])
                self.assertEqual(broker({"accounts": bad}).fetch_accounts(["A"]), [])
                self.assertEqual(
                    broker({"investments": bad}).fetch_investments(["A"]), []
                )

    def test_an_offset_that_is_not_an_integer_ends_the_paging(self) -> None:
        for bad in ("x", 1e400, 2.9, True, "9" * 5000, None, [50]):
            with self.subTest(bad=bad):
                reader = broker({"connections": [{"a": 1}], "next_offset": bad})

                self.assertEqual(reader.fetch_connections(), [{"a": 1}])

    def test_an_offset_follows_as_an_integer_or_its_digits(self) -> None:
        for following in (50, "50"):
            with self.subTest(following=following):
                reader = broker(
                    {"connections": [{"a": 1}], "next_offset": following},
                    {"connections": [{"b": 2}]},
                )

                self.assertEqual(reader.fetch_connections(), [{"a": 1}, {"b": 2}])
                self.assertEqual(reader.client.offsets, [0, 50])


class Properties(unittest.TestCase):
    @PINNED
    @given(result=TOOL_RESULTS)
    def test_tool_payload_returns_or_raises_mcp_error(
        self, result: dict[str, Any]
    ) -> None:
        # Returning is fine; McpError is the promise; anything else fails here.
        with contextlib.suppress(McpError):
            mcp_client.tool_payload(result=result)

    @PINNED
    @given(stored=st.dictionaries(st.sampled_from(OAuthState.__slots__), JSON))
    def test_a_stored_state_loads_typed_or_asks_for_a_sign_in(
        self, stored: dict[str, Any]
    ) -> None:
        try:
            loaded = OAuthState.from_json(json.dumps(stored))

        except SignInRequired:
            return

        self.assertIsInstance(loaded.expires_at, float)
        self.assertTrue(math.isfinite(loaded.expires_at))
        loaded.expired(now=0.0)

    @PINNED
    @given(
        connections=CONNECTIONS,
        accounts=ACCOUNTS,
        investments=INVESTMENTS,
        allow_stale=st.booleans(),
    )
    def test_the_sync_never_raises_and_records_nothing_stale(
        self,
        connections: list[dict[str, Any]],
        accounts: list[dict[str, Any]],
        investments: list[dict[str, Any]],
        allow_stale: bool,
    ) -> None:
        wanted: list[str] = [str(a.get("name") or "") for a in accounts]
        rows, _ = select_accounts(
            wanted,
            accounts,
            sync_times(connections),
            now=NOW,
            max_age_days=3,
            allow_stale=allow_stale,
        )

        for row in rows:
            for holding in account_holdings(investments, str(row.get("id") or "")):
                for amount in (holding.units, holding.price, holding.value):
                    self.assertTrue(amount is None or math.isfinite(amount))

            if not allow_stale:
                age: int = (NOW.date() - dt.date.fromisoformat(row["synced"])).days
                self.assertTrue(-1 <= age <= 3, age)


if __name__ == "__main__":
    unittest.main()
