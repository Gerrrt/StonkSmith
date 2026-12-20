# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""
Save each account's snapshot straight into a running Wealthfolio.

``stonksmithdb wealthfolio --push`` writes the CSV files as the plain command
does, then hands the same snapshots to Wealthfolio's own MCP server, so the
dashboard is current the morning after a nightly sync with nobody importing
anything. ``etc.wealthfolio`` builds the snapshots; this module only delivers
them.

**What it talks to.** Wealthfolio's desktop app runs an MCP server on
``127.0.0.1`` when *Settings -> AI agent access* is on, guarded by a Personal
Access Token the operator creates there. Seven of its tools are used:
``get_accounts``, ``get_holdings_snapshots`` and ``get_asset`` to read;
``prepare_holdings_snapshot`` then ``commit_holdings_snapshot`` to save a
snapshot; and ``prepare_quote_import`` then ``commit_quote_import`` to save the
day's price of a fund Wealthfolio cannot price itself. Each pair is
Wealthfolio's own preview and save, behind the same services as its holdings
form and its price editor, so nothing here writes to its database by any other
route. The token needs Accounts (read), Holdings & value (read) and Holdings
(write), plus Market data (write) only when an account holds such a fund.

**Every account, every night, at the right value.** A fund that is not a
ticker -- TSP's ``C Fund`` or ``L 2050``, a 529 portfolio -- has no price
Wealthfolio can fetch, so left alone it would show its first price forever and
the dashboard would drift from the portfolio a little more each day. So such a
fund is created in Wealthfolio as a hand-priced asset the first time it is
pushed, and every push then saves StonkSmith's unit price for it on the
snapshot's date. An account made only of such funds and cash, which is what TSP
is, needs no import by hand at all. Only assets Wealthfolio itself marks as
priced by hand are priced: a market listing keeps its provider's prices, and a
quote saved over one would freeze it.

**The token is only ever sent to Wealthfolio itself.** Wealthfolio takes port
8639 if it is free and a random one if not, and writes the port it got to
``mcp.lock`` in its app data directory. So the port is read from that file and
never assumed: a fixed port is a name anyone on the machine can claim first,
and whatever answers it would be handed the token. The file must be a regular
file, owned by this user and writable by nobody else, and the process it names
must be alive and, on POSIX, this user's. Anything less means Wealthfolio is
not running, and the push is skipped without the token leaving the keyring.
The HTTP client ignores proxy settings from the environment, so the request
cannot be routed off the machine either.

**Or a server, named once.** Wealthfolio also runs as a self-hosted web server,
which serves the same MCP tools at ``/mcp`` when it is started with
``WF_MCP_ENABLED=true``. ``[WEALTHFOLIO] url`` names one, and then no lock file
is read: the URL is the operator's statement of where Wealthfolio is, made once
in a file only they can write. It must be https, so the token goes only to a
server that proves it is that name, or plain http to 127.0.0.1. A server whose
certificate comes from a private CA is verified against ``[WEALTHFOLIO]
ca_file`` and nothing else. A server is meant to be up, so one that cannot be
reached fails the run, where a closed desktop app does not.

**Nothing is guessed.** A snapshot replaces whatever Wealthfolio holds on its
date, and a position left out of it is a position sold. So an account is pushed
only when every symbol in it already names one asset in that account's stored
snapshots: a new symbol needs Wealthfolio's importer to confirm its exchange
and type once, by hand, and the push says so and leaves the account alone
rather than dropping the position or inventing a listing. An average cost
StonkSmith does not know is carried from Wealthfolio's stored position rather
than sent as zero, which would book the whole position as gain.

What it prints is counts, never quantities or money, for the same reason the
export's report is.
"""

from __future__ import annotations

import json
import os
import ssl
import stat
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from stonksmith.etc.health import need_person
from stonksmith.etc.mcp_client import (
    PROTOCOL_VERSION,
    McpClient,
    McpError,
    OAuthState,
    SignInRequired,
)
from stonksmith.etc.wealthfolio import CASH_SYMBOL, is_ticker

if TYPE_CHECKING:
    from collections.abc import Callable

    from stonksmith.etc.config import WealthfolioServer
    from stonksmith.etc.wealthfolio import AccountExport, Export

#: Wealthfolio's Tauri identifier, which names its app data directory.
APP_IDENTIFIER: str = "com.teymz.wealthfolio"

#: The discovery file the desktop app writes while its MCP server is running.
LOCK_FILE_NAME: str = "mcp.lock"

#: The only lock file layout this reads.
LOCK_FILE_VERSION: int = 1

#: A lock file is a few dozen bytes; anything past this is not one.
LOCK_FILE_LIMIT: int = 4096

#: Keyring account holding the Personal Access Token, under the ``wealthfolio``
#: namespace.
TOKEN_ACCOUNT: str = "token"  # noqa: S105 -- a keyring entry name, not a secret

#: Seconds to wait on Wealthfolio. Local, so a slow answer is a stuck app.
TIMEOUT: float = 30.0

#: What the operator is told when the token is missing or refused.
SETUP_HINT: str = (
    "create one in Wealthfolio under Settings -> AI agent access with Accounts "
    "(read), Holdings & value (read) and Holdings (write), and Market data "
    "(write) for a fund it cannot price, then run "
    "`stonksmithdb wealthfolio --set-token`"
)

#: The instrument type a hand-priced fund is created with. Wealthfolio reads it
#: as an equity; with a MANUAL quote mode it needs no exchange or provider.
FUND_TYPE: str = "MUTUAL_FUND"

#: The snapshot source Wealthfolio computes from activities. A Holdings-mode
#: account keeps these from Transactions mode but never reads them.
CALCULATED_SOURCE: str = "CALCULATED"

#: Wealthfolio's limit on quotes in one call.
QUOTE_BATCH: int = 100


class NotRunning(Exception):
    """Wealthfolio's MCP server is not there to talk to. Not a failure."""


def app_data_dir(platform: str = sys.platform, home: Path | None = None) -> Path:
    """
    Where Wealthfolio's desktop app keeps its data, as Tauri resolves it.
    :param platform: ``sys.platform``
    :param home: The home directory, for tests
    :return: The directory
    :rtype: Path
    """

    base: Path = home if home is not None else Path.home()

    if platform == "darwin":
        return base / "Library" / "Application Support" / APP_IDENTIFIER

    if platform.startswith("win"):
        roaming: str = os.environ.get("APPDATA", "")
        root: Path = Path(roaming) if roaming else base / "AppData" / "Roaming"
        return root / APP_IDENTIFIER

    xdg: str = os.environ.get("XDG_DATA_HOME", "")
    return (Path(xdg) if xdg else base / ".local" / "share") / APP_IDENTIFIER


def _alive_and_ours(pid: int) -> bool:
    """
    Whether a process is running and belongs to this user.

    Signal 0 checks without delivering anything: it fails with
    ProcessLookupError for no such process and PermissionError for another
    user's. POSIX only. On Windows ``os.kill`` with any other signal terminates
    the process, so it is not called there at all.
    :param pid: The process id
    :return: True when it is running as this user
    :rtype: bool
    """

    if os.name != "posix":
        return True

    try:
        os.kill(pid, 0)

    except OSError:
        return False

    return True


def read_port(lock: Path, alive: Callable[[int], bool] = _alive_and_ours) -> int:
    """
    The port Wealthfolio's MCP server is listening on, from its lock file.
    :param lock: The lock file
    :param alive: Whether a pid is running as this user
    :return: The port
    :rtype: int
    :raises NotRunning: When the file is missing, untrustworthy or stale
    """

    # Opened without following a link and checked through the descriptor, so
    # the file that is checked is the file that is read.
    flags: int = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)

    try:
        descriptor: int = os.open(lock, flags)

    except FileNotFoundError as e:
        raise NotRunning("Wealthfolio's MCP server is not running") from e

    except OSError as e:
        raise NotRunning(f"its lock file could not be opened: {e.strerror}") from e

    with os.fdopen(descriptor, "rb") as handle:
        info: os.stat_result = os.fstat(handle.fileno())

        if not stat.S_ISREG(info.st_mode):
            raise NotRunning("its lock file is not a regular file")

        if hasattr(os, "getuid") and info.st_uid != os.getuid():
            raise NotRunning("its lock file belongs to another user")

        if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            raise NotRunning("its lock file is writable by other users")

        raw: bytes = handle.read(LOCK_FILE_LIMIT + 1)

    if len(raw) > LOCK_FILE_LIMIT:
        raise NotRunning("its lock file is too large to be one")

    try:
        data: Any = json.loads(raw.decode("utf-8"))

    except (ValueError, RecursionError) as e:
        raise NotRunning("its lock file is not readable JSON") from e

    if not isinstance(data, dict) or data.get("lockFileVersion") != LOCK_FILE_VERSION:
        raise NotRunning("its lock file is not a layout this understands")

    port: Any = data.get("port")
    pid: Any = data.get("pid")

    if type(port) is not int or not 0 < port < 65536:
        raise NotRunning("its lock file names no usable port")

    if type(pid) is not int or pid <= 0:
        raise NotRunning("its lock file names no process")

    if not alive(pid):
        raise NotRunning("its lock file is left over from a run that has ended")

    return port


class _NoRefresh:
    """A token store with nothing to load or save: a PAT is not renewed."""

    def load(self) -> OAuthState | None:
        return None

    def save(self, state: OAuthState) -> None:
        return None


class TokenClient(McpClient):
    """
    ``McpClient``, speaking to one Wealthfolio with a fixed token.

    A Personal Access Token is not renewed: a 401 means the operator revoked
    it or it expired, and the only fix is a new one.
    """

    def __init__(self, http: httpx.Client, resource: str, token: str) -> None:
        # Not super().__init__(): that refuses http://, deliberately, and the
        # desktop app is only ever plain http on loopback. Every attribute it
        # sets is set here instead. The resource is checked by whoever builds
        # it: LocalClient from a port, get_wealthfolio_server from the config.
        self.http = http
        self.resource = resource
        self.store = _NoRefresh()
        self.client_name = "StonkSmith"
        self.clock = lambda: 0.0
        self.state = None
        self.session_id = ""
        self.initialized = False
        self.next_id = 1
        self.token = token

    def _token(self) -> str:
        return self.token

    def refresh(self) -> None:
        raise SignInRequired(f"Wealthfolio refused the token; {SETUP_HINT}")


class LocalClient(TokenClient):
    """
    The desktop app's server, on this machine.

    The parent requires HTTPS, which is right for a server across a network
    and impossible here, where the traffic never leaves the loopback
    interface. The endpoint is built from a port and nothing else, so it can
    only ever be ``127.0.0.1``.
    """

    def __init__(self, http: httpx.Client, port: int, token: str) -> None:
        super().__init__(
            http=http, resource=f"http://127.0.0.1:{port}/mcp", token=token
        )


def local_http() -> httpx.Client:
    """
    An HTTP client that cannot be pointed anywhere but where it is told.

    ``trust_env=False`` ignores HTTP_PROXY and friends: a proxy set for the
    rest of the machine would otherwise receive the bearer token, since few
    NO_PROXY lists name 127.0.0.1. No redirects are followed, for the same
    reason.
    :return: The client
    :rtype: httpx.Client
    """

    return httpx.Client(
        timeout=TIMEOUT,
        trust_env=False,
        follow_redirects=False,
        headers={"MCP-Protocol-Version": PROTOCOL_VERSION},
    )


def server_http(server: WealthfolioServer) -> httpx.Client:
    """
    An HTTP client for a Wealthfolio server, holding it to its certificate.

    Built as ``local_http`` is, for its reasons: proxy settings from the
    environment are ignored and no redirect is followed, so the token goes to
    the configured URL and nowhere else. With ``ca_file`` set, that file is the
    only CA trusted, so a private CA is not added to the public ones and the
    public ones cannot vouch for the lab's server.
    :param server: The server
    :return: The client
    :rtype: httpx.Client
    """

    verify: ssl.SSLContext | bool = True

    if server.ca_file is not None:
        verify = ssl.create_default_context(cafile=str(server.ca_file))

    return httpx.Client(
        timeout=TIMEOUT,
        trust_env=False,
        follow_redirects=False,
        verify=verify,
        headers={"MCP-Protocol-Version": PROTOCOL_VERSION},
    )


@dataclass(frozen=True, slots=True)
class Stored:
    """What Wealthfolio already holds for one account."""

    #: Symbol, uppercased, to (asset id, stored average cost). None for a
    #: symbol two stored assets share, which cannot be told apart.
    assets: dict[str, tuple[str, float | None] | None]


def _as_list(value: Any) -> list[Any]:
    """A JSON array, or an empty list for anything else."""

    return value if isinstance(value, list) else []


def _number(value: Any) -> float | None:
    """A JSON number or numeric text, or None."""

    if isinstance(value, bool):
        return None

    try:
        number: float = float(value)

    except TypeError, ValueError:
        return None

    return number if number == number and abs(number) != float("inf") else None


def find_account(client: McpClient, name: str) -> dict[str, Any]:
    """
    The one Wealthfolio account with this name, checked fit for a snapshot.
    :param client: The MCP client
    :param name: The account's name in Wealthfolio
    :return: The account
    :rtype: dict[str, Any]
    :raises McpError: When there is not exactly one, or it cannot take a snapshot
    """

    payload: Any = client.call_tool(
        "get_accounts", {"includeHidden": True, "includeArchived": False}
    )
    accounts: list[Any] = _as_list(
        payload.get("accounts") if isinstance(payload, dict) else None
    )
    matches: list[dict[str, Any]] = [
        account
        for account in accounts
        if isinstance(account, dict)
        and isinstance(account.get("name"), str)
        and account["name"].strip().casefold() == name.strip().casefold()
    ]

    if not matches:
        raise McpError(f"Wealthfolio has no account named {name!r}")

    if len(matches) > 1:
        raise McpError(f"Wealthfolio has {len(matches)} accounts named {name!r}")

    account: dict[str, Any] = matches[0]

    if account.get("trackingMode") != "HOLDINGS":
        raise McpError(
            f"Wealthfolio's {name!r} does not track holdings; set its tracking "
            "mode to Holdings"
        )

    if account.get("provider"):
        raise McpError(
            f"Wealthfolio's {name!r} is synced by a broker connection, which "
            "owns its snapshots"
        )

    if not isinstance(account.get("id"), str) or not account["id"]:
        raise McpError(f"Wealthfolio gave no id for {name!r}")

    return account


def stored_assets(
    client: McpClient, account_id: str, date: str | None = None
) -> Stored:
    """
    Every asset one of the account's stored snapshots holds, by symbol.

    An account with no snapshot yet holds nothing, which is not an error: an
    account of hand-priced funds is pushed from empty, and one with a ticker in
    it is stopped by that ticker, with the reason.

    The listing names every snapshot stored, but a dated read returns only
    those the account's mode reads: in Holdings mode, which the push requires,
    never a ``CALCULATED`` one, which Wealthfolio keeps from the account's time
    in Transactions mode in case it is switched back. Choosing one of those
    asks for a date the read then says does not exist, so they are skipped.
    :param client: The MCP client
    :param account_id: Wealthfolio's account id
    :param date: The snapshot to read; the newest when None
    :return: The assets
    :rtype: Stored
    """

    if date is None:
        listing: Any = client.call_tool(
            "get_holdings_snapshots", {"accountId": account_id}
        )
        snapshots: list[Any] = _as_list(
            listing.get("snapshots") if isinstance(listing, dict) else None
        )
        dates: list[str] = sorted(
            (
                snapshot["date"]
                for snapshot in snapshots
                if isinstance(snapshot, dict)
                and isinstance(snapshot.get("date"), str)
                and str(snapshot.get("source", "")).upper() != CALCULATED_SOURCE
            ),
            reverse=True,
        )

        if not dates:
            return Stored(assets={})

        date = dates[0]

    newest: Any = client.call_tool(
        "get_holdings_snapshots", {"accountId": account_id, "date": date}
    )
    assets: dict[str, tuple[str, float | None] | None] = {}

    for position in _as_list(
        newest.get("positions") if isinstance(newest, dict) else None
    ):
        if not isinstance(position, dict):
            continue

        asset_id: Any = position.get("assetId")
        symbol: Any = position.get("symbol")

        if not isinstance(asset_id, str) or not isinstance(symbol, str):
            continue

        key: str = symbol.strip().upper()
        found: tuple[str, float | None] = (
            asset_id,
            _number(position.get("averageCost")),
        )
        assets[key] = None if key in assets and assets[key] != found else found

    return Stored(assets=assets)


def snapshot_arguments(
    account: AccountExport, account_id: str, stored: Stored
) -> dict[str, Any]:
    """
    The arguments for Wealthfolio's snapshot tools, from one account's export.

    Every position names an asset Wealthfolio already holds, except a fund
    that is not a ticker, which is described as a new hand-priced asset for
    Wealthfolio to create. Not a ticker means a space in its name, or a code
    ``[WEALTHFOLIO] hand_priced`` names. Cash is the export's ``$CASH`` row,
    or an explicit empty list when it wrote none: Wealthfolio reads a missing
    cash list as "keep what was there".
    :param account: The account's export
    :param account_id: Wealthfolio's account id
    :param stored: What Wealthfolio already holds for it
    :return: The arguments
    :rtype: dict[str, Any]
    :raises McpError: When a ticker has no single stored asset
    """

    dates: set[str] = {row[0] for row in account.holdings}

    if len(dates) != 1:
        raise McpError("its snapshot has no single date")

    positions: list[dict[str, Any]] = []
    cash: list[dict[str, Any]] = []
    unknown: list[str] = []
    ambiguous: list[str] = []

    for _date, symbol, quantity, average, currency in account.holdings:
        if symbol == CASH_SYMBOL:
            cash.append({"currency": currency, "amount": float(quantity)})
            continue

        key: str = symbol.strip().upper()
        known = stored.assets.get(key, ())

        if known == () and (not is_ticker(symbol) or key in account.hand_priced):
            positions.append(new_fund(symbol, quantity, average, currency))
            continue

        if known == ():
            unknown.append(symbol)
            continue

        if known is None:
            ambiguous.append(symbol)
            continue

        asset_id, stored_cost = known
        position: dict[str, Any] = {"assetId": asset_id, "quantity": float(quantity)}
        cost: float | None = float(average) if average else stored_cost

        if cost is not None:
            position["averageCost"] = cost

        positions.append(position)

    if unknown:
        raise McpError(
            f"{len(unknown)} symbol{'s' if len(unknown) != 1 else ''} "
            f"({', '.join(sorted(unknown))}) not in Wealthfolio yet; import its "
            "holdings file there once to confirm the listing"
        )

    if ambiguous:
        raise McpError(
            f"{', '.join(sorted(ambiguous))} names more than one asset in "
            "Wealthfolio, so the push cannot tell which"
        )

    return {
        "accountId": account_id,
        "date": dates.pop(),
        "positions": positions,
        "cash": cash,
    }


def new_fund(symbol: str, quantity: str, average: str, currency: str) -> dict[str, Any]:
    """
    A snapshot position that creates a hand-priced fund in Wealthfolio.

    No exchange and no provider, because there is none: the fund is priced
    only by the quotes the push saves for it. An average cost StonkSmith knows
    goes with it, and Wealthfolio takes that as the fund's first price until
    the push's own quote replaces it on the same day.
    :param symbol: The fund's name, as the source gave it
    :param quantity: Units, as the export wrote them
    :param average: Average cost per unit, or empty
    :param currency: Its currency
    :return: The position
    :rtype: dict[str, Any]
    """

    position: dict[str, Any] = {
        "symbol": symbol.strip(),
        "name": symbol.strip(),
        "quoteCcy": currency,
        "instrumentType": FUND_TYPE,
        "quoteMode": "MANUAL",
        "quantity": float(quantity),
    }

    if average:
        position["averageCost"] = float(average)

    return position


def _messages(values: Any) -> list[str]:
    """Wealthfolio's errors, as short printable text."""

    return [
        "".join(ch for ch in value if ch.isprintable())[:200]
        for value in _as_list(values)
        if isinstance(value, str)
    ]


def save_snapshot(client: McpClient, arguments: dict[str, Any]) -> dict[str, int]:
    """
    Preview a snapshot, and save it only when the preview has no errors.
    :param client: The MCP client
    :param arguments: The snapshot's arguments
    :return: The preview's summary: added, changed, unchanged, removed
    :rtype: dict[str, int]
    :raises McpError: When the preview or the save refuses it
    """

    preview: Any = client.call_tool("prepare_holdings_snapshot", arguments)

    if not isinstance(preview, dict):
        raise McpError("Wealthfolio's preview was not an object")

    errors: list[str] = _messages(preview.get("errors"))

    if errors or preview.get("ready") is not True:
        raise McpError(
            "Wealthfolio refused the snapshot: " + ("; ".join(errors) or "not ready")
        )

    saved: Any = client.call_tool("commit_holdings_snapshot", arguments)

    if not isinstance(saved, dict) or saved.get("committed") is not True:
        detail: list[str] = _messages(
            saved.get("errors") if isinstance(saved, dict) else None
        )
        raise McpError(
            "Wealthfolio did not save the snapshot: "
            + ("; ".join(detail) or "no reason given")
        )

    summary: Any = preview.get("summary")
    counts: dict[str, int] = {}

    for key in ("added", "changed", "unchanged", "removed"):
        value: Any = summary.get(key) if isinstance(summary, dict) else None
        counts[key] = value if type(value) is int else 0

    return counts


def hand_priced(client: McpClient, stored: Stored) -> dict[str, tuple[str, str]]:
    """
    The stored assets Wealthfolio prices by hand, by symbol.

    Asked of Wealthfolio, one asset at a time, rather than inferred from the
    symbol: a fund code the importer was told is a manual asset is one, and a
    ticker is not, whatever either looks like.
    :param client: The MCP client
    :param stored: The account's stored assets
    :return: Symbol to (asset id, quote currency)
    :rtype: dict[str, tuple[str, str]]
    """

    found: dict[str, tuple[str, str]] = {}

    for symbol, known in sorted(stored.assets.items()):
        if known is None:
            continue

        detail: Any = client.call_tool("get_asset", {"assetId": known[0]})
        asset: Any = detail.get("asset") if isinstance(detail, dict) else None

        if (
            isinstance(asset, dict)
            and asset.get("quoteMode") == "MANUAL"
            and isinstance(asset.get("quoteCurrency"), str)
        ):
            found[symbol] = (known[0], asset["quoteCurrency"])

    return found


def quote_rows(
    account: AccountExport, date: str, manual: dict[str, tuple[str, str]]
) -> list[dict[str, Any]]:
    """
    The day's price for each hand-priced fund the export has a price for.
    :param account: The account's export
    :param date: The snapshot's date
    :param manual: Symbol to (asset id, quote currency), from ``hand_priced``
    :return: Rows for Wealthfolio's quote tools
    :rtype: list[dict[str, Any]]
    :raises McpError: When a fund is quoted in a currency the export is not in
    """

    currencies: dict[str, str] = {
        symbol.strip().upper(): currency
        for _date, symbol, _quantity, _average, currency in account.holdings
    }
    rows: list[dict[str, Any]] = []

    for symbol, price in sorted(account.prices.items()):
        key: str = symbol.strip().upper()

        if key not in manual:
            continue

        asset_id, quote_currency = manual[key]

        if currencies.get(key) != quote_currency:
            raise McpError(
                f"{symbol} is priced in {quote_currency} in Wealthfolio, not "
                f"{currencies.get(key)}"
            )

        rows.append(
            {
                "assetId": asset_id,
                "date": date,
                "price": round(price, 6),
                "currency": quote_currency,
            }
        )

    return rows


def save_quotes(client: McpClient, rows: list[dict[str, Any]]) -> int:
    """
    Preview the day's prices, then save them, StonkSmith's over any other.

    The push owns the prices of the hand-priced funds in the accounts it is
    named for, as it owns their snapshots: a different price stored for the
    day is a figure StonkSmith has since revised, or the first price
    Wealthfolio took from the average cost, so it is replaced rather than left
    as a conflict that would stop every price after it. A row the preview
    calls invalid stops the batch, and nothing in it is saved.
    :param client: The MCP client
    :param rows: From ``quote_rows``
    :return: How many prices were saved, not counting ones already stored
    :rtype: int
    :raises McpError: When the preview or the save refuses a row
    """

    saved: int = 0

    for start in range(0, len(rows), QUOTE_BATCH):
        batch: list[dict[str, Any]] = [
            dict(row) for row in rows[start : start + QUOTE_BATCH]
        ]
        preview: Any = client.call_tool("prepare_quote_import", {"quotes": batch})
        results: list[Any] = _as_list(
            preview.get("rows") if isinstance(preview, dict) else None
        )

        if len(results) != len(batch):
            raise McpError("Wealthfolio's price preview did not answer every row")

        for row, result in zip(batch, results, strict=True):
            outcome: Any = result.get("outcome") if isinstance(result, dict) else None

            if outcome == "conflict":
                row["overwrite"] = True

            elif outcome not in ("create", "update", "skip"):
                detail: list[str] = _messages(
                    result.get("errors") if isinstance(result, dict) else None
                )
                raise McpError(
                    "Wealthfolio refused a price: "
                    + ("; ".join(detail) or f"outcome {outcome!r}")
                )

        committed: Any = client.call_tool("commit_quote_import", {"quotes": batch})

        if not isinstance(committed, dict) or committed.get("committed") is not True:
            detail = _messages(
                committed.get("message") if isinstance(committed, dict) else None
            )
            raise McpError(
                "Wealthfolio did not save the prices: "
                + ("; ".join(detail) or "no reason given")
            )

        count: Any = committed.get("saved")
        saved += count if type(count) is int else 0

    return saved


def push_account(
    client: McpClient, account: AccountExport, name: str
) -> tuple[str, list[str]]:
    """
    Save one account's snapshot, then its hand-priced funds' prices.
    :param client: The MCP client
    :param account: The account's export
    :param name: Its name in Wealthfolio
    :return: (what was saved, for the printout; any failure after the save)
    :rtype: tuple[str, list[str]]
    :raises McpError: When the snapshot was not saved
    """

    target: dict[str, Any] = find_account(client=client, name=name)
    arguments: dict[str, Any] = snapshot_arguments(
        account=account,
        account_id=target["id"],
        stored=stored_assets(client=client, account_id=target["id"]),
    )
    counts: dict[str, int] = save_snapshot(client=client, arguments=arguments)
    created: int = sum("assetId" not in position for position in arguments["positions"])
    said: str = (
        f"snapshot for {arguments['date']} saved, "
        f"{len(arguments['positions'])} positions ({counts['added']} added, "
        f"{counts['changed']} changed, {counts['removed']} removed)"
    )

    if created:
        said += f", {created} new hand-priced fund{'s' if created != 1 else ''}"

    if not account.prices:
        return said, []

    try:
        # Read back from the day just saved, so a fund created by it has an id.
        manual = hand_priced(
            client=client,
            stored=stored_assets(
                client=client, account_id=target["id"], date=arguments["date"]
            ),
        )
        rows: list[dict[str, Any]] = quote_rows(
            account=account, date=arguments["date"], manual=manual
        )
        priced: int = save_quotes(client=client, rows=rows) if rows else 0

    except SignInRequired:
        raise

    except (McpError, httpx.HTTPError) as e:
        problem: str = f"its prices were not saved, {e}"

        if "scope" in str(e).casefold():
            problem += (
                "; a hand-priced fund needs the token to have Market data (write)"
            )

        return said, [problem]

    if rows:
        said += f", {len(rows)} hand-priced ({priced} new prices)"

    return said, []


def push(
    export: Export, mapping: dict[str, str], client: McpClient
) -> tuple[list[str], bool]:
    """
    Save every mapped account's snapshot into Wealthfolio.

    One account refusing does not stop the rest, and fails the run: an account
    the operator asked to push that was not pushed is a dashboard going stale.
    :param export: The export, already built
    :param mapping: StonkSmith label to Wealthfolio account name
    :param client: The MCP client
    :return: (lines to print; whether the run should exit non-zero)
    :rtype: tuple[list[str], bool]
    """

    lines: list[str] = []
    failed: bool = False
    by_label: dict[str, AccountExport] = {
        account.label: account for account in export.accounts
    }

    for label in sorted(set(mapping) - set(by_label)):
        lines.append(f"[-] {label}: no such account in this workspace, so not pushed")
        failed = True

    for label, account in by_label.items():
        name: str | None = mapping.get(label)

        if name is None:
            continue

        if not account.holdings:
            lines.append(f"[-] {label}: nothing to push")
            failed = True
            continue

        try:
            said, after = push_account(client=client, account=account, name=name)

        except SignInRequired:
            raise

        except (McpError, httpx.HTTPError) as e:
            lines.append(f"[-] {label} -> {name}: not pushed, {e}")
            failed = True
            continue

        lines.append(f"[+] {label} -> {name}: {said}")

        for problem in after:
            lines.append(f"[-] {label} -> {name}: {problem}")
            failed = True

    unnamed: list[str] = sorted(
        label for label, account in by_label.items() if label not in mapping
    )

    if unnamed:
        lines.append(
            f"[*] {len(unnamed)} account{'s' if len(unnamed) != 1 else ''} not "
            "named under [WEALTHFOLIO] accounts, so not in the dashboard: "
            + ", ".join(unnamed)
        )

    return lines, failed


def run_push(
    export: Export,
    mapping: dict[str, str],
    token: str | None,
    lock: Path,
    http_factory: Callable[[], httpx.Client] | None = None,
    alive: Callable[[int], bool] = _alive_and_ours,
    server: WealthfolioServer | None = None,
) -> tuple[list[str], bool]:
    """
    Find Wealthfolio, and push to it if it is there.

    The desktop app not running is reported and is not a failure: it is closed
    on most nights it is not being looked at, and the files are written either
    way. A server that cannot be reached is a failure, because a server is
    meant to be up. A missing or refused token is a failure, because the
    operator asked for this by naming accounts and it can never work as set up.
    :param export: The export, already built and written
    :param mapping: StonkSmith label to Wealthfolio account name
    :param token: The Personal Access Token, or None
    :param lock: The desktop app's lock file, unread when there is a server
    :param http_factory: Builds the HTTP client, for tests
    :param alive: Whether a pid is running as this user
    :param server: The configured server, or None for the desktop app
    :return: (lines to print; whether the run should exit non-zero)
    :rtype: tuple[list[str], bool]
    """

    if not mapping:
        return [
            (
                "[*] No accounts are named under [WEALTHFOLIO] accounts, so "
                "nothing was pushed"
            )
        ], False

    if not token:
        need_person(reason=f"No Wealthfolio token is stored; {SETUP_HINT}")
        return [f"[-] No Wealthfolio token is stored; {SETUP_HINT}"], True

    if server is not None:
        return push_to_server(
            export=export,
            mapping=mapping,
            token=token,
            server=server,
            http_factory=http_factory or (lambda: server_http(server)),
        )

    try:
        port: int = read_port(lock=lock, alive=alive)

    except NotRunning as e:
        return [f"[*] Not pushed: {e}. The files above are current."], False

    with (http_factory or local_http)() as http:
        try:
            health: httpx.Response = http.get(f"http://127.0.0.1:{port}/health")
            alive_server: bool = (
                health.status_code == 200
                and health.json().get("server") == "wealthfolio-mcp"
            )

        except httpx.HTTPError, ValueError, AttributeError, RecursionError:
            alive_server = False

        if not alive_server:
            return [
                (
                    "[*] Not pushed: nothing answering on Wealthfolio's port is "
                    "its MCP server. The files above are current."
                )
            ], False

        lines: list[str] = [f"[*] Pushing to Wealthfolio on 127.0.0.1:{port}"]

        try:
            pushed, failed = push(
                export=export,
                mapping=mapping,
                client=LocalClient(http=http, port=port, token=token),
            )

        except SignInRequired as e:
            need_person(reason=f"{e}")
            return [*lines, f"[-] {e}"], True

        except (McpError, httpx.HTTPError) as e:
            return [*lines, f"[-] Wealthfolio's MCP server failed: {e}"], True

    return [*lines, *pushed], failed


def _unreachable(e: httpx.HTTPError) -> str:
    """Why a server could not be reached, with the fix when it is the CA."""

    if "CERTIFICATE_VERIFY_FAILED" in str(e):
        return (
            "its certificate did not verify; if it comes from a private CA, "
            "set [WEALTHFOLIO] ca_file to that CA's certificate"
        )

    return f"{type(e).__name__}: {e}"


def push_to_server(
    export: Export,
    mapping: dict[str, str],
    token: str,
    server: WealthfolioServer,
    http_factory: Callable[[], httpx.Client],
) -> tuple[list[str], bool]:
    """
    Push to a self-hosted Wealthfolio named by ``[WEALTHFOLIO] url``.

    The session is opened before any account is read, so a server that is
    down, or up with its MCP endpoint off, is one line rather than the same
    failure once per account.
    :param export: The export, already built and written
    :param mapping: StonkSmith label to Wealthfolio account name
    :param token: The Personal Access Token
    :param server: The server
    :param http_factory: Builds the HTTP client
    :return: (lines to print; whether the run should exit non-zero)
    :rtype: tuple[list[str], bool]
    """

    lines: list[str] = [f"[*] Pushing to Wealthfolio at {server.endpoint}"]

    with http_factory() as http:
        client: TokenClient = TokenClient(
            http=http, resource=server.endpoint, token=token
        )

        try:
            client.initialize()

        except SignInRequired as e:
            need_person(reason=f"{e}")
            return [*lines, f"[-] {e}"], True

        except McpError as e:
            return [
                *lines,
                (
                    f"[-] Not pushed: {e} Is WF_MCP_ENABLED=true on the server, "
                    "and does WF_MCP_ALLOWED_HOSTS, if set, name it? The files "
                    "above are current."
                ),
            ], True

        except httpx.HTTPError as e:
            return [
                *lines,
                (
                    f"[-] Not pushed: could not reach it, {_unreachable(e)}. "
                    "The files above are current."
                ),
            ], True

        try:
            pushed, failed = push(export=export, mapping=mapping, client=client)

        except SignInRequired as e:
            need_person(reason=f"{e}")
            return [*lines, f"[-] {e}"], True

        except (McpError, httpx.HTTPError) as e:
            return [*lines, f"[-] Wealthfolio's MCP server failed: {e}"], True

    return [*lines, *pushed], failed
