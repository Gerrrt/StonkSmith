"""The MCP client signs in once, by hand, and a scheduled run never does.

Monarch's connector is reached through OAuth, so what this file pins is the
part that would fail quietly or dangerously: a refresh that is refused must
become SignInRequired rather than a browser nobody is watching; a token must
never be sent over plain HTTP or to an issuer that is not the one asked for; a
redirect with the wrong state must be refused; and the answer must be read
whether the server replies in JSON or in an event stream.

Everything runs against httpx.MockTransport. Nothing here reaches Monarch --
api.monarch.com is not reachable from where this was written, which is the
reason the first sign-in on a real machine is the live test, and
docs/brokers.md says so.
"""

import json
import threading
import unittest
import urllib.parse
import urllib.request
from http.server import HTTPServer
from typing import Any

import httpx

from stonksmith.etc import mcp_client
from stonksmith.etc.mcp_client import (
    McpClient,
    McpError,
    OAuthState,
    SignInRequired,
    discover,
    parse_rpc,
    resource_metadata_url,
    sign_in,
    tool_payload,
)

RESOURCE = "https://mcp.example.com/mcp"
ISSUER = "https://auth.example.com"
TOKEN = f"{ISSUER}/token"


class MemoryStore:
    def __init__(self, state: OAuthState | None = None) -> None:
        self.state = state
        self.saves = 0

    def load(self) -> OAuthState | None:
        return self.state

    def save(self, state: OAuthState) -> None:
        self.state = state
        self.saves += 1


def stored(**overrides: Any) -> OAuthState:
    fields: dict[str, Any] = {
        "resource": RESOURCE,
        "client_id": "client-1",
        "redirect_uri": "http://127.0.0.1:8765/callback",
        "token_endpoint": TOKEN,
        "access_token": "access-old",
        "refresh_token": "refresh-1",
        "expires_at": 0.0,
    }
    fields.update(overrides)
    return OAuthState(**fields)


def rpc_result(request: httpx.Request, result: dict[str, Any]) -> httpx.Response:
    body = json.loads(request.content)
    return httpx.Response(
        200, json={"jsonrpc": "2.0", "id": body.get("id"), "result": result}
    )


class Server:
    """A fake MCP server and token endpoint, recording what reached it."""

    def __init__(self, tool_text: str = '{"result": "{\\"accounts\\": []}"}') -> None:
        self.tool_text = tool_text
        self.seen: list[httpx.Request] = []
        self.valid_token = "access-old"
        self.refresh_status = 200

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)

        if str(request.url) == TOKEN:
            if self.refresh_status != 200:
                return httpx.Response(self.refresh_status, json={"error": "x"})
            self.valid_token = "access-new"
            return httpx.Response(
                200,
                json={
                    "access_token": "access-new",
                    "refresh_token": "refresh-2",
                    "expires_in": 3600,
                },
            )

        if request.headers.get("authorization") != f"Bearer {self.valid_token}":
            return httpx.Response(401)

        if not request.content:
            return httpx.Response(400)

        body = json.loads(request.content)

        if "id" not in body:
            return httpx.Response(202)

        if body["method"] == "initialize":
            response = rpc_result(request, {"protocolVersion": "2025-06-18"})
            response.headers["mcp-session-id"] = "session-9"
            return response

        return rpc_result(
            request, {"content": [{"type": "text", "text": self.tool_text}]}
        )


def client(server: Server, store: MemoryStore, now: float = 1_000.0) -> McpClient:
    return McpClient(
        http=httpx.Client(transport=httpx.MockTransport(server)),
        resource=RESOURCE,
        store=store,
        client_name="StonkSmith",
        clock=lambda: now,
    )


class UnattendedTests(unittest.TestCase):
    def test_a_tool_call_initializes_then_carries_the_session(self) -> None:
        server = Server(tool_text='{"result": "{\\"accounts\\": [{\\"id\\": 1}]}"}')

        payload = client(server, MemoryStore(stored())).call_tool("GetAccounts", {})

        self.assertEqual(payload, {"accounts": [{"id": 1}]})
        methods = [json.loads(r.content).get("method") for r in server.seen]
        self.assertEqual(
            methods, ["initialize", "notifications/initialized", "tools/call"]
        )
        self.assertEqual(server.seen[-1].headers["mcp-session-id"], "session-9")

    def test_an_expired_token_is_refreshed_and_the_rotation_kept(self) -> None:
        server = Server()
        store = MemoryStore(stored(expires_at=500.0))

        client(server, store, now=1_000.0).call_tool("GetAccounts", {})

        self.assertEqual(str(server.seen[0].url), TOKEN)
        assert store.state is not None
        self.assertEqual(store.state.access_token, "access-new")
        self.assertEqual(store.state.refresh_token, "refresh-2")

    def test_a_401_refreshes_once_and_retries(self) -> None:
        server = Server()
        server.valid_token = "rotated-server-side"
        store = MemoryStore(stored())

        # The refresh hands out access-new, which the server then accepts.
        client(server, store).call_tool("GetAccounts", {})

        self.assertEqual(store.saves, 1)

    def test_a_refused_refresh_asks_for_a_person_not_a_browser(self) -> None:
        server = Server()
        server.refresh_status = 400
        store = MemoryStore(stored(expires_at=1.0))

        with self.assertRaises(SignInRequired):
            client(server, store).call_tool("GetAccounts", {})

        self.assertEqual(store.saves, 0)

    def test_nothing_stored_is_sign_in_required(self) -> None:
        with self.assertRaises(SignInRequired):
            client(Server(), MemoryStore()).call_tool("GetAccounts", {})

    def test_a_state_for_another_server_is_not_sent_to_this_one(self) -> None:
        server = Server()

        with self.assertRaises(SignInRequired):
            client(
                server, MemoryStore(stored(resource="https://other.example/mcp"))
            ).call_tool("GetAccounts", {})

        self.assertEqual(server.seen, [])

    def test_no_token_ever_leaves_over_plain_http(self) -> None:
        server = Server()
        store = MemoryStore(
            stored(token_endpoint="http://auth.example.com/token", expires_at=1.0)
        )

        with self.assertRaises(McpError):
            client(server, store, now=1e12).call_tool("GetAccounts", {})

        self.assertEqual(server.seen, [])

        with self.assertRaises(McpError):
            McpClient(
                http=httpx.Client(),
                resource="http://mcp.example.com/mcp",
                store=store,
                client_name="x",
            )

    def test_a_tool_error_is_raised_not_returned_as_data(self) -> None:
        with self.assertRaises(McpError):
            tool_payload({"isError": True, "content": [{"type": "text", "text": "no"}]})

    def test_an_unreadable_stored_state_asks_for_a_sign_in(self) -> None:
        with self.assertRaises(SignInRequired):
            OAuthState.from_json("not json")

        with self.assertRaises(SignInRequired):
            OAuthState.from_json("{}")

    def test_the_state_round_trips(self) -> None:
        state = stored(expires_at=1234.5)
        self.assertEqual(OAuthState.from_json(state.to_json()), state)


class WireFormatTests(unittest.TestCase):
    def test_an_event_stream_answer_is_found_after_a_notification(self) -> None:
        body = (
            'event: message\ndata: {"jsonrpc":"2.0","method":"notifications/x"}\n\n'
            'event: message\ndata: {"jsonrpc":"2.0","id":7,"result":{"ok":1}}\n\n'
        )
        response = httpx.Response(
            200, text=body, headers={"content-type": "text/event-stream"}
        )

        self.assertEqual(parse_rpc(response, 7)["result"], {"ok": 1})

    def test_an_event_stream_without_the_answer_is_an_error(self) -> None:
        response = httpx.Response(
            200, text="data: {}\n\n", headers={"content-type": "text/event-stream"}
        )

        with self.assertRaises(McpError):
            parse_rpc(response, 1)

    def test_structured_content_is_preferred(self) -> None:
        self.assertEqual(
            tool_payload({"structuredContent": {"a": 1}, "content": []}), {"a": 1}
        )

    def test_the_bearer_challenge_names_the_metadata(self) -> None:
        self.assertEqual(
            resource_metadata_url(
                'Bearer error="invalid_token", '
                'resource_metadata="https://mcp.example.com/.well-known/x"'
            ),
            "https://mcp.example.com/.well-known/x",
        )
        self.assertIsNone(resource_metadata_url('Bearer realm="x"'))


def auth_server(
    issuer_claimed: str = ISSUER,
    registration: bool = True,
    pkce: tuple[str, ...] = ("S256",),
    token_endpoint: str = TOKEN,
) -> Any:
    def handle(request: httpx.Request) -> httpx.Response:
        url = str(request.url)

        if url == RESOURCE:
            return httpx.Response(
                401,
                headers={
                    "www-authenticate": 'Bearer resource_metadata="'
                    'https://mcp.example.com/.well-known/oauth-protected-resource/mcp"'
                },
            )
        if url.endswith("/.well-known/oauth-protected-resource/mcp"):
            return httpx.Response(
                200, json={"resource": RESOURCE, "authorization_servers": [ISSUER]}
            )
        if url == f"{ISSUER}/.well-known/oauth-authorization-server":
            metadata: dict[str, Any] = {
                "issuer": issuer_claimed,
                "authorization_endpoint": f"{ISSUER}/authorize",
                "token_endpoint": token_endpoint,
                "code_challenge_methods_supported": list(pkce),
            }
            if registration:
                metadata["registration_endpoint"] = f"{ISSUER}/register"
            return httpx.Response(200, json=metadata)
        if url == f"{ISSUER}/register":
            return httpx.Response(201, json={"client_id": "client-new"})
        if url == TOKEN:
            form = urllib.parse.parse_qs(request.content.decode())
            handle.form = form  # type: ignore[attr-defined]
            return httpx.Response(
                200,
                json={
                    "access_token": "a",
                    "refresh_token": "r",
                    "expires_in": 60,
                },
            )
        return httpx.Response(404)

    return handle


class DiscoveryTests(unittest.TestCase):
    def _discover(self, **kwargs: Any) -> Any:
        return discover(
            http=httpx.Client(transport=httpx.MockTransport(auth_server(**kwargs))),
            resource=RESOURCE,
        )

    def test_the_endpoints_are_read_off_the_metadata(self) -> None:
        found = self._discover()

        self.assertEqual(found.token_endpoint, TOKEN)
        self.assertEqual(found.registration_endpoint, f"{ISSUER}/register")

    def test_an_issuer_that_names_another_is_refused(self) -> None:
        with self.assertRaisesRegex(McpError, "different issuer"):
            self._discover(issuer_claimed="https://evil.example.com")

    def test_no_registration_is_refused(self) -> None:
        with self.assertRaisesRegex(McpError, "dynamic client"):
            self._discover(registration=False)

    def test_no_pkce_is_refused(self) -> None:
        with self.assertRaisesRegex(McpError, "PKCE"):
            self._discover(pkce=("plain",))

    def test_a_plain_http_token_endpoint_is_refused(self) -> None:
        with self.assertRaisesRegex(McpError, "non-HTTPS"):
            self._discover(token_endpoint="http://auth.example.com/token")


class SignInTests(unittest.TestCase):
    def _free_port(self) -> int:
        with HTTPServer(("127.0.0.1", 0), mcp_client._Callback) as probe:
            return probe.server_address[1]

    def _run(self, reply: Any) -> tuple[Any, MemoryStore, Any]:
        handler = auth_server()
        store = MemoryStore()
        port = self._free_port()
        outcome: dict[str, Any] = {}
        # The browser runs on its own thread, and sign_in can return the moment
        # the code is captured -- before this side has read the page back. So
        # the result is only read once the browser has finished too.
        browsed = threading.Event()

        def browser(url: str) -> None:
            try:
                query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
                outcome["query"] = query
                with urllib.request.urlopen(reply(query, port), timeout=5) as page:
                    outcome["page"] = page.read()
            finally:
                browsed.set()

        def run() -> None:
            try:
                outcome["state"] = sign_in(
                    http=httpx.Client(transport=httpx.MockTransport(handler)),
                    resource=RESOURCE,
                    store=store,
                    client_name="StonkSmith",
                    scopes=("mcp:read",),
                    port=port,
                    open_browser=browser,
                    timeout=10,
                )
            except McpError as e:
                outcome["error"] = e

        worker = threading.Thread(target=run)
        worker.start()
        worker.join(timeout=20)
        browsed.wait(timeout=20)

        return outcome, store, handler

    def test_a_good_redirect_is_exchanged_with_the_verifier(self) -> None:
        def reply(query: dict[str, list[str]], port: int) -> str:
            state = query["state"][0]
            return f"http://127.0.0.1:{port}/callback?code=c-1&state={state}"

        outcome, store, handler = self._run(reply)

        self.assertNotIn("error", outcome)
        self.assertEqual(outcome["query"]["code_challenge_method"], ["S256"])
        self.assertEqual(outcome["query"]["resource"], [RESOURCE])
        self.assertEqual(handler.form["code"], ["c-1"])
        self.assertTrue(handler.form["code_verifier"][0])
        assert store.state is not None
        self.assertEqual(store.state.client_id, "client-new")
        self.assertEqual(store.state.refresh_token, "r")
        # The landing page echoes nothing from the request.
        self.assertNotIn(b"c-1", outcome["page"])

    def test_a_redirect_with_the_wrong_state_is_refused(self) -> None:
        def reply(query: dict[str, list[str]], port: int) -> str:
            del query
            return f"http://127.0.0.1:{port}/callback?code=c-1&state=forged"

        outcome, store, _ = self._run(reply)

        self.assertIsInstance(outcome.get("error"), McpError)
        self.assertIsNone(store.state)

    def test_a_refusal_on_the_consent_screen_is_reported(self) -> None:
        def reply(query: dict[str, list[str]], port: int) -> str:
            state = query["state"][0]
            return f"http://127.0.0.1:{port}/callback?error=access_denied&state={state}"

        outcome, store, _ = self._run(reply)

        self.assertIn("access_denied", str(outcome.get("error")))
        self.assertIsNone(store.state)


if __name__ == "__main__":
    unittest.main()
