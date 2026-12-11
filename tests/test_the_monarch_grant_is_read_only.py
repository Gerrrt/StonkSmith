# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""The Monarch sign-in asks for read, and a token that can write is not kept.

``sign_in()`` used to put the whole of the server's ``scopes_supported`` into
the authorization request. Monarch advertises ``mcp:write`` beside
``mcp:read``, so a client that only ever calls three reading tools was asking
for a refresh token that could recategorise transactions, edit balances and
delete rules. That is TM-17 in docs/threat-model.md, and the only thing between
it and the keyring was the operator choosing read-only on a consent screen.

A scope is invisible at runtime: a token consented too widely works exactly as
well as a narrow one, so no test that merely completes a sign-in can tell the
difference. These read the ``scope`` parameter the browser was actually sent,
and what reached the store when the server answers with more than was asked.

Everything runs against httpx.MockTransport and a loopback listener. Nothing
here reaches Monarch.
"""

import threading
import unittest
import urllib.parse
import urllib.request
from http.server import HTTPServer
from typing import Any

import httpx

from stonksmith.brokers.monarch import broker as monarch
from stonksmith.etc import mcp_client
from stonksmith.etc.mcp_client import McpError, OAuthState, sign_in

RESOURCE = "https://mcp.example.com/mcp"
ISSUER = "https://auth.example.com"
TOKEN = f"{ISSUER}/token"

#: Spelled out rather than read off the broker, so a change to SCOPES cannot
#: make the assertion agree with itself.
READ = "mcp:read"
WRITE = "mcp:write"


class MemoryStore:
    def __init__(self) -> None:
        self.state: OAuthState | None = None

    def load(self) -> OAuthState | None:
        return self.state

    def save(self, state: OAuthState) -> None:
        self.state = state


def monarch_like(granted: str | None = None) -> Any:
    """An auth server advertising read and write, as Monarch's does."""

    def handle(request: httpx.Request) -> httpx.Response:
        url = str(request.url)

        if url == RESOURCE:
            return httpx.Response(401)
        if url == "https://mcp.example.com/.well-known/oauth-protected-resource/mcp":
            return httpx.Response(
                200,
                json={
                    "resource": RESOURCE,
                    "authorization_servers": [ISSUER],
                    "scopes_supported": [READ, WRITE],
                },
            )
        if url == f"{ISSUER}/.well-known/oauth-authorization-server":
            return httpx.Response(
                200,
                json={
                    "issuer": ISSUER,
                    "authorization_endpoint": f"{ISSUER}/authorize",
                    "token_endpoint": TOKEN,
                    "registration_endpoint": f"{ISSUER}/register",
                    "code_challenge_methods_supported": ["S256"],
                },
            )
        if url == f"{ISSUER}/register":
            return httpx.Response(201, json={"client_id": "client-new"})
        if url == TOKEN:
            tokens: dict[str, Any] = {
                "access_token": "a",
                "refresh_token": "r",
                "expires_in": 60,
            }
            if granted is not None:
                tokens["scope"] = granted
            return httpx.Response(200, json=tokens)
        return httpx.Response(404)

    return handle


class SignInScopeTests(unittest.TestCase):
    def _free_port(self) -> int:
        with HTTPServer(("127.0.0.1", 0), mcp_client._Callback) as probe:
            return probe.server_address[1]

    def _sign_in(
        self, scopes: tuple[str, ...], granted: str | None = None
    ) -> tuple[dict[str, Any], MemoryStore]:
        store = MemoryStore()
        port = self._free_port()
        outcome: dict[str, Any] = {}
        browsed = threading.Event()

        def browser(url: str) -> None:
            try:
                query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
                outcome["query"] = query
                back = (
                    f"http://127.0.0.1:{port}/callback?code=c-1"
                    f"&state={query['state'][0]}"
                )
                with urllib.request.urlopen(back, timeout=5) as page:
                    page.read()
            finally:
                browsed.set()

        try:
            sign_in(
                http=httpx.Client(transport=httpx.MockTransport(monarch_like(granted))),
                resource=RESOURCE,
                store=store,
                client_name="StonkSmith",
                scopes=scopes,
                port=port,
                open_browser=browser,
                timeout=10,
            )
        except McpError as e:
            outcome["error"] = e

        if "query" in outcome or "error" not in outcome:
            browsed.wait(timeout=20)

        return outcome, store

    def test_only_the_named_scope_is_asked_for_though_write_is_offered(self) -> None:
        outcome, store = self._sign_in((READ,))

        self.assertNotIn("error", outcome)
        self.assertEqual(outcome["query"]["scope"], [READ])
        self.assertIsNotNone(store.state)

    def test_a_token_granted_write_anyway_is_not_stored(self) -> None:
        outcome, store = self._sign_in((READ,), granted=f"{READ} {WRITE}")

        self.assertIn(WRITE, str(outcome.get("error")))
        self.assertIsNone(store.state)

    def test_a_token_granted_what_was_asked_is_stored(self) -> None:
        outcome, store = self._sign_in((READ,), granted=READ)

        self.assertNotIn("error", outcome)
        self.assertIsNotNone(store.state)

    def test_a_scope_the_server_does_not_offer_stops_before_the_browser(
        self,
    ) -> None:
        outcome, store = self._sign_in(("mcp:readonly",))

        self.assertIn("does not offer", str(outcome.get("error")))
        self.assertNotIn("query", outcome)
        self.assertIsNone(store.state)

    def test_no_scopes_is_refused_rather_than_left_to_the_server(self) -> None:
        outcome, store = self._sign_in(())

        self.assertIsInstance(outcome.get("error"), McpError)
        self.assertNotIn("query", outcome)
        self.assertIsNone(store.state)


class MonarchBrokerScopeTests(unittest.TestCase):
    def test_the_broker_asks_for_read_and_nothing_that_writes(self) -> None:
        self.assertEqual(monarch.SCOPES, (READ,))


if __name__ == "__main__":
    unittest.main()
