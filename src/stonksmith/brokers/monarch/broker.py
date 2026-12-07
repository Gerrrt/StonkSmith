"""
Monarch broker class.

Reads accounts Monarch Money already aggregates, through Monarch's own MCP
connector at https://api.monarch.com/mcp. Written for Ally Invest, which no
other route reaches unattended: Ally honours no restored session, and SnapTrade
does not cover it. Monarch does, through an aggregator StonkSmith cannot sign up
for itself.

**Only the official connector, on purpose.** Monarch's terms forbid reaching the
service "programmatically by macro or other automated means", which the
unofficial GraphQL libraries do. The MCP connector is the interface Monarch
publishes for exactly this -- a signed-in tool reading the user's own accounts
-- and it signs in through OAuth, so StonkSmith never sees the Monarch password.

**Read-only by construction.** The only tools called are three readers:
GetConnectionHealth, GetAccounts and GetInvestments. Monarch's consent screen
offers read-only as its default; choose it.

BrokerLoader imports this file by path and reads the module-level ``Broker``
alias at the bottom, so imports here must be absolute.
"""

import webbrowser
from typing import Any

from stonksmith.etc.api_connection import ApiConnection
from stonksmith.etc.logger import StonkSmithAdapter
from stonksmith.etc.secrets import get_secret, keyring_key, set_secret

#: Matches the directory name, which is also the keyring namespace, the
#: <name>.db stem and the CLI subcommand.
BROKER_NAME = "monarch"

#: Monarch's official MCP endpoint.
MCP_URL = "https://api.monarch.com/mcp"

#: Keyring account holding the OAuth state as JSON.
OAUTH_ACCOUNT = "oauth"

#: What Monarch's consent screen calls this client.
CLIENT_NAME = "StonkSmith"

#: Every Monarch tool takes an intent, which Monarch records for its data
#: providers. Generic, and the same on every call.
INTENT = "investment_tracking"

SIGN_IN_HINT = (
    "Sign in once, by hand: uv run stonksmith monarch -M monarch --sign-in. "
    "Choose read-only on Monarch's consent screen."
)


class KeyringTokenStore:
    """The OAuth state, kept in the OS keyring as one JSON entry."""

    def __init__(self) -> None:
        self.key: str = keyring_key(broker=BROKER_NAME, username=OAUTH_ACCOUNT)

    def load(self) -> Any:
        from stonksmith.etc.mcp_client import OAuthState

        text: str | None = get_secret(key=self.key)

        return OAuthState.from_json(text) if text else None

    def save(self, state: Any) -> None:
        set_secret(key=self.key, secret=state.to_json())


class MonarchBroker(ApiConnection):
    """Read Monarch-aggregated accounts through Monarch's MCP connector."""

    session_label = "monarch"

    def __init__(self) -> None:
        super().__init__()
        self.broker = "Monarch"
        self.name = "Monarch"
        self.http: Any = None

    def broker_logger(self) -> None:
        """Set up logger for the Monarch broker class."""

        self.logger = StonkSmithAdapter(
            extra={"broker": self.broker, "username": self.username},
            logger=self.logger.logger,
        )

    def create_conn_obj(self) -> bool:
        """
        Build the client, signing in first when --sign-in asked for it.
        :return: True when the client is ready
        :rtype: bool
        """

        # Imported here: every broker.py is imported by path whenever brokers
        # are listed, and a run that never touches Monarch should not pay for
        # httpx.
        import httpx

        from stonksmith.etc.mcp_client import McpClient, McpError, sign_in

        store = KeyringTokenStore()
        self.http = httpx.Client(timeout=30.0, follow_redirects=False)

        if getattr(self.args, "sign_in", False):
            port: int = int(getattr(self.args, "port", 8765))
            self.logger.display(
                msg=(
                    "Opening Monarch's sign-in in your browser. Choose read-only "
                    f"access; it returns to http://127.0.0.1:{port}/callback."
                ),
            )

            try:
                sign_in(
                    http=self.http,
                    resource=MCP_URL,
                    store=store,
                    client_name=CLIENT_NAME,
                    port=port,
                    open_browser=webbrowser.open,
                )

            except (McpError, httpx.HTTPError, OSError) as e:
                self.logger.fail(msg=f"Monarch sign-in failed: {e}")
                return False

            self.logger.success(msg="Signed in to Monarch; stored in the keyring.")

        else:
            try:
                stored: Any = store.load()

            except McpError as e:
                self.logger.fail(msg=f"{e} {SIGN_IN_HINT}")
                return False

            if stored is None:
                self.logger.fail(msg=f"Monarch is not signed in. {SIGN_IN_HINT}")
                return False

        self.client = McpClient(
            http=self.http, resource=MCP_URL, store=store, client_name=CLIENT_NAME
        )

        return True

    def verify_access(self) -> bool:
        """
        Open the MCP session, which proves the stored sign-in still works.
        :return: True when Monarch accepted it
        :rtype: bool
        """

        import httpx

        from stonksmith.etc.mcp_client import McpError, SignInRequired

        try:
            self.client.initialize()

        except SignInRequired as e:
            self.logger.fail(msg=f"Monarch needs a sign-in: {e} {SIGN_IN_HINT}")
            return False

        except (McpError, httpx.HTTPError) as e:
            self.logger.fail(msg=f"Could not reach Monarch: {e}")
            return False

        return True

    def _call(self, name: str, **arguments: Any) -> dict[str, Any]:
        payload: Any = self.client.call_tool(
            name=name, arguments={"intent": INTENT, **arguments}
        )

        return payload if isinstance(payload, dict) else {}

    def fetch_connections(self) -> list[dict[str, Any]]:
        """
        Every connection and its accounts' last sync time, following pages.
        :return: One dictionary per connection
        :rtype: list[dict[str, Any]]
        """

        collected: list[dict[str, Any]] = []
        offset: int = 0

        # Bounded: a next_offset that never ends must not loop forever.
        for _ in range(20):
            page: dict[str, Any] = self._call(
                "GetConnectionHealth", limit=50, offset=offset
            )
            collected.extend(
                dict(entry)
                for entry in page.get("connections") or []
                if isinstance(entry, dict)
            )
            following: Any = page.get("next_offset")

            if following is None or int(following) <= offset:
                break

            offset = int(following)

        return collected

    def fetch_accounts(self, names: list[str]) -> list[dict[str, Any]]:
        """
        The named accounts, with their current balances.
        :param names: Monarch account names, exactly as Monarch shows them
        :return: One dictionary per account
        :rtype: list[dict[str, Any]]
        """

        return [
            dict(entry)
            for entry in self._call("GetAccounts", accounts=names).get("accounts") or []
            if isinstance(entry, dict)
        ]

    def fetch_investments(self, names: list[str]) -> list[dict[str, Any]]:
        """
        Current holdings in the named accounts, one entry per security.
        :param names: Monarch account names
        :return: One dictionary per security, split by account inside
        :rtype: list[dict[str, Any]]
        """

        return [
            dict(entry)
            for entry in self._call("GetInvestments", accounts=names).get("investments")
            or []
            if isinstance(entry, dict)
        ]

    def teardown(self) -> None:
        """Close the HTTP client."""

        if self.http is not None:
            self.http.close()
            self.http = None

        super().teardown()


#: BrokerLoader reads this off the path-loaded module.
Broker = MonarchBroker
