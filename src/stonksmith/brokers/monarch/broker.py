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

**Read-only by construction.** The only tools called are readers:
GetConnectionHealth, GetAccounts and GetInvestments for the account sync, and
GetCashFlow and GetNetWorthHistory for the cash-flow module. The sign-in asks
for ``mcp:read`` alone (SCOPES below). Monarch's consent screen offers read-only as
its default; choose it.

BrokerLoader imports this file by path and reads the module-level ``Broker``
alias at the bottom, so imports here must be absolute.
"""

import json
import webbrowser
from typing import Any

from stonksmith.etc.api_connection import ApiConnection
from stonksmith.etc.health import need_person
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

#: The only scope the sign-in asks for. Monarch also advertises mcp:write, and
#: asking for everything it advertises is how a read-only client came to hold a
#: token that could write (TM-17 in docs/threat-model.md).
SCOPES: tuple[str, ...] = ("mcp:read",)

#: Every Monarch tool takes an intent, which Monarch records for its data
#: providers. Generic: one per kind of read, never anything about the person.
INTENT = "investment_tracking"

#: The intent of the cash-flow module's reads.
CASH_FLOW_INTENT = "cash_flow_planning"

#: The intent of the net-worth read.
NET_WORTH_INTENT = "net_worth_tracking"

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
                    scopes=SCOPES,
                    port=port,
                    open_browser=webbrowser.open,
                )

            except (McpError, httpx.HTTPError, OSError) as e:
                self.logger.fail(msg=f"Monarch sign-in failed: {e}")
                return False

            self.logger.success(
                msg=(
                    f"Signed in to Monarch with {' '.join(SCOPES)} only; stored "
                    "in the keyring."
                ),
            )

        else:
            try:
                stored: Any = store.load()

            except McpError as e:
                self.logger.fail(msg=f"{e} {SIGN_IN_HINT}")
                need_person(reason=f"Monarch needs a sign-in. {SIGN_IN_HINT}")
                return False

            if stored is None:
                self.logger.fail(msg=f"Monarch is not signed in. {SIGN_IN_HINT}")
                need_person(reason=f"Monarch needs a sign-in. {SIGN_IN_HINT}")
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
            need_person(reason=f"Monarch needs a sign-in. {SIGN_IN_HINT}")
            return False

        except (McpError, httpx.HTTPError) as e:
            self.logger.fail(msg=f"Could not reach Monarch: {e}")
            return False

        return True

    def _call(
        self, name: str, intent: str = INTENT, **arguments: Any
    ) -> dict[str, Any]:
        payload: Any = self.client.call_tool(
            name=name, arguments={"intent": intent, **arguments}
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
            collected.extend(_records(page.get("connections")))
            following: int | None = _offset(page.get("next_offset"))

            if following is None or following <= offset:
                break

            offset = following

        return collected

    def fetch_accounts(self, names: list[str]) -> list[dict[str, Any]]:
        """
        The named accounts, with their current balances.
        :param names: Monarch account names, exactly as Monarch shows them
        :return: One dictionary per account
        :rtype: list[dict[str, Any]]
        """

        return _records(self._call("GetAccounts", accounts=names).get("accounts"))

    def fetch_investments(self, names: list[str]) -> list[dict[str, Any]]:
        """
        Current holdings in the named accounts, one entry per security.
        :param names: Monarch account names
        :return: One dictionary per security, split by account inside
        :rtype: list[dict[str, Any]]
        """

        return _records(self._call("GetInvestments", accounts=names).get("investments"))

    def fetch_cash_flow(
        self, start: str, end: str, category_type: str, group_by_entity: str = ""
    ) -> dict[str, Any]:
        """
        Monarch's cash flow, bucketed by month, for one kind of category.

        Pending transactions are left out: their amounts still change, and a
        stored month would keep whatever a pending charge said on the night.
        :param start: First day, YYYY-MM-DD
        :param end: Last day, YYYY-MM-DD
        :param category_type: "income" or "expense"
        :param group_by_entity: Also split each month, e.g. "category_group"
        :return: GetCashFlow's answer
        :rtype: dict[str, Any]
        """

        query: dict[str, str] = {"group_by_time": "month"}

        if group_by_entity:
            query["group_by_entity"] = group_by_entity

        return self._call(
            "GetCashFlow",
            intent=CASH_FLOW_INTENT,
            start_date=start,
            end_date=end,
            base_query=json.dumps(query),
            filters=json.dumps({"category_type": category_type}),
            exclude_pending=True,
        )

    def fetch_net_worth(self, start: str, end: str) -> dict[str, Any]:
        """
        Monarch's monthly net-worth readings over a span.
        :param start: First day, YYYY-MM-DD
        :param end: Last day, YYYY-MM-DD
        :return: GetNetWorthHistory's answer
        :rtype: dict[str, Any]
        """

        return self._call(
            "GetNetWorthHistory",
            intent=NET_WORTH_INTENT,
            start_date=start,
            end_date=end,
            interval="month",
        )

    def teardown(self) -> None:
        """Close the HTTP client."""

        if self.http is not None:
            self.http.close()
            self.http = None

        super().teardown()


def _offset(value: Any) -> int | None:
    """
    A page offset, as an int or the digits of one.

    Not ``int()``: it raises on ``"x"`` and on ``1e400``, outside the broker's
    McpError, and truncates ``2.9`` into a page that re-reads rows.
    :param value: The ``next_offset`` Monarch returned
    :return: The offset, or None when there is no usable one
    :rtype: int | None
    """

    if isinstance(value, bool):
        return None

    if isinstance(value, int):
        return value

    # Bounded: past 4,300 digits int() raises ValueError rather than parse.
    if isinstance(value, str) and value.isascii() and value.isdigit():
        return int(value) if len(value) <= 18 else None

    return None


def _records(listed: Any) -> list[dict[str, Any]]:
    """
    The dictionaries in a list Monarch returned, copied.

    ``x or []`` would let a number or ``true`` through to the loop, where it
    raised TypeError and failed every account's sync over one field. The
    module's own readers make the same check; this is where the data enters.
    :param listed: What the payload holds where a list of records belongs
    :return: Each dictionary in it, and nothing else
    :rtype: list[dict[str, Any]]
    """

    if not isinstance(listed, list):
        return []

    return [dict(entry) for entry in listed if isinstance(entry, dict)]


#: BrokerLoader reads this off the path-loaded module.
Broker = MonarchBroker
