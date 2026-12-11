# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""
A read-only client for one remote MCP server behind OAuth.

Written for Monarch's official connector, which is the one sanctioned way to
read what Monarch aggregates: its terms forbid reaching the service
"programmatically by macro or other automated means", which rules out the
unofficial GraphQL libraries, and it publishes this server for exactly the
tools it is meant to serve. Nothing in here is Monarch-specific, though, which
is why it lives in ``etc`` rather than inside the broker.

**Two halves, kept apart on purpose.**

* ``sign_in()`` is the only code that opens a browser or listens on a port. It
  runs when a person asks for it and never otherwise: discovery, dynamic client
  registration, an authorization code with PKCE, and a loopback redirect.
* ``McpClient`` is what a scheduled run uses. It refreshes an expired access
  token with the stored refresh token and, if that is refused, raises
  ``SignInRequired`` rather than trying to start a sign-in nobody is there for.

**What this refuses, and why each matters.**

* A non-HTTPS endpoint anywhere in discovery. Metadata names the token endpoint
  the refresh token is posted to; an ``http://`` one would put a long-lived
  credential on the wire in clear.
* Protected-resource metadata that names a different ``resource`` from the one
  it was fetched for (RFC 9728 section 3.3), and an authorization server whose
  metadata names a different ``issuer`` from the one it was fetched as (RFC 8414
  section 3.3). Otherwise a protected resource
  could point the sign-in at a server that impersonates another.
* A callback whose ``state`` does not match, compared in constant time, and any
  callback on a path other than the registered one.
* The loopback listener binds 127.0.0.1 only, accepts one request, and stops.
* A grant wider than the caller asked for. ``sign_in()`` asks for the scopes
  its caller names and nothing else -- never the whole of ``scopes_supported``,
  which on Monarch includes ``mcp:write`` -- and refuses to store a token whose
  response says it was granted a scope that was not asked for.

Tokens never reach a log line, an exception message or argv. They are stored
through the ``TokenStore`` the caller supplies, which in StonkSmith is the OS
keyring.
"""

import base64
import hashlib
import hmac
import json
import math
import secrets
import threading
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, Protocol

import httpx

#: The MCP revision this client speaks. Sent on initialize and, after it, in the
#: MCP-Protocol-Version header every request carries.
PROTOCOL_VERSION: str = "2025-06-18"

#: Seconds before expiry at which an access token is treated as expired, so a
#: token that would lapse mid-request is refreshed before it is sent.
EXPIRY_MARGIN: float = 60.0

#: How long ``sign_in`` waits for the browser to come back, in seconds.
SIGN_IN_TIMEOUT: float = 300.0

#: The page the browser lands on once the code is captured. Fixed text: nothing
#: from the request is echoed into it.
DONE_PAGE: bytes = (
    b"<!doctype html><meta charset=utf-8><title>StonkSmith</title>"
    b"<p>Signed in. You can close this tab and return to the terminal."
)


class McpError(Exception):
    """The server, or the OAuth exchange around it, refused or failed."""


class SignInRequired(McpError):
    """No usable token is stored, and a person has to sign in again."""


@dataclass(frozen=True, slots=True)
class OAuthState:
    """Everything a later run needs to call the server without a person."""

    #: The MCP endpoint this state was issued for, so a store holding one
    #: server's tokens is never sent to another.
    resource: str
    client_id: str
    redirect_uri: str
    token_endpoint: str
    access_token: str
    refresh_token: str = ""
    #: Unix seconds; 0 when the server did not say.
    expires_at: float = 0.0

    def to_json(self) -> str:
        """Serialize for storage."""

        return json.dumps(asdict(self), sort_keys=True)

    @classmethod
    def from_json(cls, text: str) -> OAuthState:
        """
        Read a stored state back.
        :raises SignInRequired: When the stored text is not a state this wrote
        """

        unreadable = SignInRequired(
            "The stored sign-in could not be read; sign in again."
        )

        try:
            data: Any = json.loads(text)
            state = cls(**{key: data[key] for key in cls.__slots__ if key in data})

        # RecursionError: json gives up on deep nesting that way, not with a
        # ValueError, and a keyring entry is not text this process wrote until
        # it has been checked.
        except (ValueError, TypeError, RecursionError) as e:
            raise unreadable from e

        # A field of the wrong type loads and then fails later, at the first
        # comparison or header it reaches: an expiry of "x" raised TypeError
        # from expired() on every scheduled run, outside SignInRequired.
        texts_ok: bool = all(
            isinstance(getattr(state, key), str)
            for key in cls.__slots__
            if key != "expires_at"
        )
        expiry: Any = state.expires_at

        if (
            not texts_ok
            or isinstance(expiry, bool)
            or not isinstance(expiry, int | float)
            or not math.isfinite(expiry)
        ):
            raise unreadable

        # JSON has one number type; the field has one too.
        return replace(state, expires_at=float(expiry))

    def expired(self, now: float) -> bool:
        """Whether the access token should be refreshed before use."""

        return bool(self.expires_at) and now >= self.expires_at - EXPIRY_MARGIN


class TokenStore(Protocol):
    """Where an ``OAuthState`` is kept between runs."""

    def load(self) -> OAuthState | None: ...

    def save(self, state: OAuthState) -> None: ...


def require_https(url: str, what: str) -> str:
    """
    Refuse any endpoint that would carry a credential in clear.
    :param url: The URL to check
    :param what: What it is, for the message
    :return: The URL, unchanged
    :raises McpError: When it is not https
    """

    if urllib.parse.urlsplit(url).scheme != "https":
        raise McpError(f"Refusing a non-HTTPS {what}: {url}")

    return url


def _json(response: httpx.Response, what: str) -> dict[str, Any]:
    """A JSON object from a response, or an error naming what was asked for."""

    if response.status_code >= 400:
        raise McpError(f"{what} failed with HTTP {response.status_code}.")

    try:
        body: Any = response.json()

    # RecursionError is how json refuses nesting too deep for its stack. It is
    # not a ValueError, and a server choosing it must not end the run with a
    # traceback instead of this one exception.
    except (ValueError, RecursionError) as e:
        raise McpError(f"{what} did not return JSON.") from e

    if not isinstance(body, dict):
        raise McpError(f"{what} did not return a JSON object.")

    return body


def _items(value: Any) -> list[Any]:
    """
    A JSON array from a server, or nothing.

    ``x or []`` is not this: it passes a number, a string or ``true`` straight
    through to a ``for`` or an ``in``, which is a TypeError or, for a string, a
    substring test that reads ``"S256"`` as supporting S256 by accident.
    :param value: What the server sent where an array belongs
    :return: It, when it is a list; otherwise an empty one
    :rtype: list[Any]
    """

    return value if isinstance(value, list) else []


def _well_known(base: str, name: str) -> str:
    """
    RFC 8414 / RFC 9728 path insertion: the well-known segment goes between the
    origin and the path, so ``https://a.example/mcp`` becomes
    ``https://a.example/.well-known/<name>/mcp``.
    """

    parts = urllib.parse.urlsplit(base)
    path: str = parts.path.rstrip("/")

    return urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc, f"/.well-known/{name}{path}", "", "")
    )


def resource_metadata_url(www_authenticate: str) -> str | None:
    """
    The ``resource_metadata`` parameter of a Bearer challenge, if it names one.
    :param www_authenticate: The WWW-Authenticate header of a 401
    :return: The metadata URL, or None
    """

    for part in www_authenticate.split(","):
        key, _, value = part.strip().partition("=")

        if key.strip().lower().endswith("resource_metadata"):
            return value.strip().strip('"') or None

    return None


@dataclass(frozen=True, slots=True)
class AuthServer:
    """The endpoints sign-in needs, read off the server's own metadata."""

    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    registration_endpoint: str
    scopes: tuple[str, ...] = ()


def discover(http: httpx.Client, resource: str) -> AuthServer:
    """
    Find the authorization server that guards ``resource``, and its endpoints.

    The MCP authorization spec's order: ask the resource itself, read the
    protected-resource metadata it points at (or the well-known location), take
    the first authorization server it names, and read that server's metadata.
    :param http: The HTTP client
    :param resource: The MCP endpoint
    :return: The endpoints
    :raises McpError: When any step is missing, refused or not HTTPS
    """

    require_https(resource, "MCP endpoint")

    probe: httpx.Response = http.post(
        resource,
        json={"jsonrpc": "2.0", "id": 0, "method": "ping"},
        headers={"Accept": "application/json, text/event-stream"},
    )
    metadata_url: str = resource_metadata_url(
        probe.headers.get("www-authenticate", "")
    ) or _well_known(resource, "oauth-protected-resource")

    protected: dict[str, Any] = _json(
        http.get(require_https(metadata_url, "resource metadata URL")),
        "Reading the protected-resource metadata",
    )

    # RFC 9728 section 3.3: the metadata must name the very resource it was
    # fetched for. The URL can come from a 401's challenge, so without this a
    # challenge pointing at another server's metadata would send the sign-in
    # to whatever authorization server that one names. Exact, as the RFC
    # says; Monarch's reads "https://api.monarch.com/mcp", checked 2026-12-08.
    if protected.get("resource") != resource:
        raise McpError(
            "The protected-resource metadata names a different resource from "
            "the one it was fetched for; refusing it."
        )

    servers: list[Any] = _items(protected.get("authorization_servers"))

    if not servers:
        raise McpError("The server names no authorization server.")

    issuer: str = require_https(str(servers[0]), "authorization server")

    metadata: dict[str, Any] | None = None

    for name in ("oauth-authorization-server", "openid-configuration"):
        response: httpx.Response = http.get(_well_known(issuer, name))

        if response.status_code < 400:
            metadata = _json(response, "Reading the authorization server metadata")
            break

    if metadata is None:
        raise McpError(f"No authorization server metadata at {issuer}.")

    if str(metadata.get("issuer", "")).rstrip("/") != issuer.rstrip("/"):
        raise McpError(
            "The authorization server's metadata names a different issuer from "
            "the one it was fetched as; refusing it."
        )

    registration: str = str(metadata.get("registration_endpoint") or "")

    if not registration:
        raise McpError(
            "The authorization server does not offer dynamic client "
            "registration, which this client needs."
        )

    methods: list[Any] = _items(metadata.get("code_challenge_methods_supported"))

    if "S256" not in methods:
        raise McpError("The authorization server does not support PKCE S256.")

    return AuthServer(
        issuer=issuer,
        authorization_endpoint=require_https(
            str(metadata.get("authorization_endpoint") or ""), "authorization endpoint"
        ),
        token_endpoint=require_https(
            str(metadata.get("token_endpoint") or ""), "token endpoint"
        ),
        registration_endpoint=require_https(registration, "registration endpoint"),
        scopes=tuple(str(s) for s in _items(protected.get("scopes_supported"))),
    )


def pkce_pair() -> tuple[str, str]:
    """A fresh PKCE verifier and its S256 challenge (RFC 7636)."""

    verifier: str = secrets.token_urlsafe(64)
    digest: bytes = hashlib.sha256(verifier.encode("ascii")).digest()

    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _state_from_tokens(
    tokens: dict[str, Any], previous: OAuthState | None, **fields: str
) -> OAuthState:
    """Build a state from a token response, keeping a refresh token not rotated."""

    access: str = str(tokens.get("access_token") or "")

    if not access:
        raise McpError("The token response carried no access token.")

    refresh: str = str(tokens.get("refresh_token") or "") or (
        previous.refresh_token if previous else ""
    )

    return OAuthState(
        access_token=access,
        refresh_token=refresh,
        expires_at=_expiry(lifetime=tokens.get("expires_in"), now=time.time()),
        **fields,
    )


def _expiry(lifetime: Any, now: float) -> float:
    """
    When a token lapses, from the ``expires_in`` a token response carried.

    ``float()`` took the server's word for it: ``"soon"`` raised ValueError out
    of a refresh, which promises SignInRequired or McpError, and ``"inf"`` or
    ``1e400`` stored a token that never expires, so it was never refreshed
    ahead of time again. Anything but a positive finite number of seconds reads
    as "the server did not say", which is the 0 the state already allows.
    :param lifetime: The ``expires_in`` value, of whatever type it arrived as
    :param now: The current Unix time
    :return: Unix seconds, or 0.0 when unknown
    :rtype: float
    """

    if isinstance(lifetime, bool) or not isinstance(lifetime, int | float | str):
        return 0.0

    try:
        seconds: float = float(lifetime)

    except ValueError, OverflowError:
        return 0.0

    return now + seconds if math.isfinite(seconds) and seconds > 0 else 0.0


class _Callback(BaseHTTPRequestHandler):
    """Captures one redirect. Everything else about it is ignored."""

    expected_path: str = "/callback"
    query: dict[str, list[str]] | None = None

    def do_GET(self) -> None:
        parts = urllib.parse.urlsplit(self.path)

        if parts.path != self.expected_path:
            self.send_response(404)
            self.end_headers()
            return

        type(self).query = urllib.parse.parse_qs(parts.query)
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(DONE_PAGE)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # The default prints the request line, which carries the code.
        del format, args


def wait_for_code(
    server: HTTPServer,
    handler: type[_Callback],
    state: str,
    timeout: float = SIGN_IN_TIMEOUT,
) -> str:
    """
    Serve the loopback listener until the redirect arrives, then check it.
    :param server: The listener
    :param handler: Its ``_Callback`` subclass, where the redirect lands
    :param state: The state sent with the authorization request
    :param timeout: Seconds to wait in all
    :return: The authorization code
    :raises McpError: On a timeout, an error response or a mismatched state
    """

    deadline: float = time.monotonic() + timeout
    server.timeout = 1.0

    while handler.query is None:
        if time.monotonic() > deadline:
            raise McpError("Timed out waiting for the browser sign-in.")

        server.handle_request()

    query: dict[str, list[str]] = handler.query

    if "error" in query:
        raise McpError(f"Sign-in was refused: {query['error'][0]}")

    returned: str = (query.get("state") or [""])[0]

    if not hmac.compare_digest(returned.encode(), state.encode()):
        raise McpError("The sign-in redirect carried the wrong state; refusing it.")

    code: str = (query.get("code") or [""])[0]

    if not code:
        raise McpError("The sign-in redirect carried no code.")

    return code


def sign_in(
    http: httpx.Client,
    resource: str,
    store: TokenStore,
    client_name: str,
    scopes: tuple[str, ...],
    port: int,
    open_browser: Callable[[str], Any],
    timeout: float = SIGN_IN_TIMEOUT,
) -> OAuthState:
    """
    Sign in in a browser, once, and store what later runs need.

    Only ``scopes`` is asked for. The server's ``scopes_supported`` is read to
    check each one is on offer, never to widen the request: a token holds
    whatever it was consented to for as long as it can be refreshed, so asking
    for everything advertised would leave a write grant in the keyring of a
    client that only reads.
    :param http: The HTTP client
    :param resource: The MCP endpoint
    :param store: Where the result is kept
    :param client_name: What the consent screen calls this client
    :param scopes: The scopes to ask for, and the most the token may carry
    :param port: The loopback port the redirect comes back to
    :param open_browser: Opens a URL for the person; ``webbrowser.open`` in use
    :param timeout: Seconds to wait for the person
    :return: The stored state
    """

    if not scopes:
        # An authorization request with no scope gets the server's default,
        # which is not this client's to assume is narrow.
        raise McpError("Sign-in needs the scopes to ask for; none were given.")

    server_info: AuthServer = discover(http=http, resource=resource)

    if server_info.scopes:
        missing: list[str] = [s for s in scopes if s not in server_info.scopes]

        if missing:
            raise McpError(
                f"The server does not offer {' '.join(missing)}; refusing to "
                "ask for anything wider instead."
            )

    redirect_uri: str = f"http://127.0.0.1:{port}/callback"

    registered: dict[str, Any] = _json(
        http.post(
            server_info.registration_endpoint,
            json={
                "client_name": client_name,
                "redirect_uris": [redirect_uri],
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "token_endpoint_auth_method": "none",
            },
        ),
        "Registering this client",
    )
    client_id: str = str(registered.get("client_id") or "")

    if not client_id:
        raise McpError("Registration returned no client_id.")

    verifier, challenge = pkce_pair()
    state: str = secrets.token_urlsafe(32)
    query: dict[str, str] = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": state,
        "resource": resource,
    }

    query["scope"] = " ".join(scopes)

    url: str = (
        f"{server_info.authorization_endpoint}?{urllib.parse.urlencode(query=query)}"
    )

    handler: type[_Callback] = type("Callback", (_Callback,), {"query": None})

    with HTTPServer(("127.0.0.1", port), handler) as server:
        threading.Thread(target=open_browser, args=(url,), daemon=True).start()
        code: str = wait_for_code(
            server=server, handler=handler, state=state, timeout=timeout
        )

    tokens: dict[str, Any] = _json(
        http.post(
            server_info.token_endpoint,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "client_id": client_id,
                "code_verifier": verifier,
                "resource": resource,
            },
        ),
        "Exchanging the sign-in code",
    )

    # RFC 6749 section 5.1: a token response names its scope when it differs
    # from the request. One naming more than was asked for is a write grant
    # arriving anyway, so it is refused before anything reaches the store.
    granted: Any = tokens.get("scope")
    wider: list[str] = sorted(
        set(granted.split() if isinstance(granted, str) else ()) - set(scopes)
    )

    if wider:
        raise McpError(
            f"The server granted {' '.join(wider)}, which was not asked for; "
            "refusing to store the token."
        )

    result: OAuthState = _state_from_tokens(
        tokens,
        None,
        resource=resource,
        client_id=client_id,
        redirect_uri=redirect_uri,
        token_endpoint=server_info.token_endpoint,
    )
    store.save(result)

    return result


def parse_rpc(response: httpx.Response, request_id: int) -> dict[str, Any]:
    """
    The JSON-RPC response with ``request_id``, from a JSON or an SSE body.

    Streamable HTTP lets the server answer either way, and in an event stream
    the answer may follow notifications, so each ``data:`` event is read until
    the one carrying this id.
    """

    kind: str = response.headers.get("content-type", "")

    if kind.startswith("text/event-stream"):
        for block in response.text.split("\n\n"):
            data: str = "\n".join(
                line[5:].lstrip()
                for line in block.splitlines()
                if line.startswith("data:")
            )

            if not data:
                continue

            try:
                message: Any = json.loads(data)
            except ValueError, RecursionError:
                continue

            if isinstance(message, dict) and message.get("id") == request_id:
                return message

        raise McpError("The event stream ended without an answer.")

    message = _json(response, "The MCP request")

    if message.get("id") != request_id:
        raise McpError("The MCP server answered a different request.")

    return message


def tool_payload(result: dict[str, Any]) -> Any:
    """
    The data a tool returned, decoded.

    Text content is joined and read as JSON. Monarch wraps its answer once more,
    as ``{"result": "<json text>"}``, so a string ``result`` is decoded again.
    """

    if result.get("isError"):
        text: str = " ".join(
            str(item.get("text") or "")
            for item in _items(result.get("content"))
            if isinstance(item, dict)
        )
        raise McpError(f"The tool reported an error: {text or 'no detail'}")

    structured: Any = result.get("structuredContent")
    text = "".join(
        str(item.get("text") or "")
        for item in _items(result.get("content"))
        if isinstance(item, dict) and item.get("type") == "text"
    )

    payload: Any = structured

    if payload is None:
        try:
            payload = json.loads(text)
        except (ValueError, RecursionError) as e:
            raise McpError("The tool did not return JSON.") from e

    while isinstance(payload, dict) and isinstance(payload.get("result"), str):
        try:
            payload = json.loads(payload["result"])
        except ValueError, RecursionError:
            break

    return payload


class McpClient:
    """Call tools on one MCP server, unattended, with a stored sign-in."""

    def __init__(
        self,
        http: httpx.Client,
        resource: str,
        store: TokenStore,
        client_name: str,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.http = http
        self.resource = require_https(resource, "MCP endpoint")
        self.store = store
        self.client_name = client_name
        self.clock = clock
        self.state: OAuthState | None = None
        self.session_id: str = ""
        self.initialized: bool = False
        self.next_id: int = 1

    def _token(self) -> str:
        """A current access token, refreshed first when it has expired."""

        if self.state is None:
            self.state = self.store.load()

        if self.state is None:
            raise SignInRequired("Nothing is signed in.")

        if self.state.resource != self.resource:
            raise SignInRequired("The stored sign-in is for a different server.")

        if self.state.expired(now=self.clock()):
            self.refresh()

        return self.state.access_token

    def refresh(self) -> None:
        """
        Trade the refresh token for a new access token, and store the result.
        :raises SignInRequired: When there is no refresh token or it is refused
        """

        state: OAuthState | None = self.state

        if state is None or not state.refresh_token:
            raise SignInRequired("The sign-in has expired and cannot be renewed.")

        response: httpx.Response = self.http.post(
            require_https(state.token_endpoint, "token endpoint"),
            data={
                "grant_type": "refresh_token",
                "refresh_token": state.refresh_token,
                "client_id": state.client_id,
                "resource": state.resource,
            },
        )

        if response.status_code in (400, 401):
            raise SignInRequired("The server refused to renew the sign-in.")

        self.state = _state_from_tokens(
            _json(response, "Renewing the sign-in"),
            state,
            resource=state.resource,
            client_id=state.client_id,
            redirect_uri=state.redirect_uri,
            token_endpoint=state.token_endpoint,
        )
        self.store.save(self.state)

    def _post(self, body: dict[str, Any]) -> httpx.Response:
        """One authenticated POST, renewing once on a 401."""

        for attempt in (1, 2):
            headers: dict[str, str] = {
                "Authorization": f"Bearer {self._token()}",
                "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": PROTOCOL_VERSION,
            }

            if self.session_id:
                headers["Mcp-Session-Id"] = self.session_id

            response: httpx.Response = self.http.post(
                self.resource, json=body, headers=headers
            )

            if response.status_code != 401:
                return response

            if attempt == 1:
                self.refresh()

        raise SignInRequired("The server rejected the renewed sign-in.")

    def _request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """A JSON-RPC request, returning its ``result``."""

        request_id: int = self.next_id
        self.next_id += 1

        response: httpx.Response = self._post(
            {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
        )

        if response.headers.get("mcp-session-id"):
            self.session_id = response.headers["mcp-session-id"]

        message: dict[str, Any] = parse_rpc(response=response, request_id=request_id)

        if "error" in message:
            error: Any = message["error"]
            detail: str = (
                str(error.get("message")) if isinstance(error, dict) else str(error)
            )
            raise McpError(f"{method} failed: {detail}")

        result: Any = message.get("result")

        return result if isinstance(result, dict) else {}

    def initialize(self) -> None:
        """Open the session: initialize, then the initialized notification."""

        if self.initialized:
            return

        self._request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": self.client_name, "version": "1"},
            },
        )
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.initialized = True

    def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        """
        Call one tool and return its decoded payload.
        :param name: The tool's name
        :param arguments: Its arguments
        :return: What it returned, decoded from JSON
        """

        self.initialize()

        return tool_payload(
            self._request("tools/call", {"name": name, "arguments": arguments})
        )
