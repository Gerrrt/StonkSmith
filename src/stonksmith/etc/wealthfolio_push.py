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
Access Token the operator creates there. Four of its tools are used:
``get_accounts``, ``get_holdings_snapshots``, ``prepare_holdings_snapshot`` and
``commit_holdings_snapshot``. The last two are Wealthfolio's own preview and
save, behind the same service as its holdings form, so nothing here writes to
its database by any other route. The token needs Accounts (read), Holdings &
value (read) and Holdings (write), and nothing else.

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
import stat
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from stonksmith.etc.mcp_client import (
    PROTOCOL_VERSION,
    McpClient,
    McpError,
    OAuthState,
    SignInRequired,
)
from stonksmith.etc.wealthfolio import CASH_SYMBOL

if TYPE_CHECKING:
    from collections.abc import Callable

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
    "(read), Holdings & value (read) and Holdings (write), then run "
    "`stonksmithdb wealthfolio --set-token`"
)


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


class LocalClient(McpClient):
    """
    ``McpClient``, speaking to a server on this machine with a fixed token.

    The parent requires HTTPS, which is right for a server across a network
    and impossible here, where the traffic never leaves the loopback
    interface. The endpoint is built from a port and nothing else, so it can
    only ever be ``127.0.0.1``. A Personal Access Token is not renewed: a 401
    means the operator revoked it or it expired, and the only fix is a new one.
    """

    def __init__(self, http: httpx.Client, port: int, token: str) -> None:
        # Not super().__init__(): that refuses http://, deliberately. Every
        # attribute it sets is set here instead.
        self.http = http
        self.resource = f"http://127.0.0.1:{port}/mcp"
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


def stored_assets(client: McpClient, account_id: str) -> Stored:
    """
    Every asset the account's newest stored snapshot holds, by symbol.
    :param client: The MCP client
    :param account_id: Wealthfolio's account id
    :return: The assets
    :rtype: Stored
    :raises McpError: When the account has no snapshot yet
    """

    listing: Any = client.call_tool("get_holdings_snapshots", {"accountId": account_id})
    snapshots: list[Any] = _as_list(
        listing.get("snapshots") if isinstance(listing, dict) else None
    )
    dates: list[str] = sorted(
        (
            snapshot["date"]
            for snapshot in snapshots
            if isinstance(snapshot, dict) and isinstance(snapshot.get("date"), str)
        ),
        reverse=True,
    )

    if not dates:
        raise McpError(
            "it has no snapshot yet; import its holdings file in Wealthfolio "
            "once, so the importer can confirm each listing"
        )

    newest: Any = client.call_tool(
        "get_holdings_snapshots", {"accountId": account_id, "date": dates[0]}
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

    Every position names an asset Wealthfolio already holds. Cash is the
    export's ``$CASH`` row, or an explicit empty list when it wrote none:
    Wealthfolio reads a missing cash list as "keep what was there".
    :param account: The account's export
    :param account_id: Wealthfolio's account id
    :param stored: What Wealthfolio already holds for it
    :return: The arguments
    :rtype: dict[str, Any]
    :raises McpError: When a symbol has no single stored asset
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

        known = stored.assets.get(symbol.strip().upper(), ())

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
            target: dict[str, Any] = find_account(client=client, name=name)
            arguments: dict[str, Any] = snapshot_arguments(
                account=account,
                account_id=target["id"],
                stored=stored_assets(client=client, account_id=target["id"]),
            )
            counts: dict[str, int] = save_snapshot(client=client, arguments=arguments)

        except SignInRequired:
            raise

        except (McpError, httpx.HTTPError) as e:
            lines.append(f"[-] {label} -> {name}: not pushed, {e}")
            failed = True
            continue

        lines.append(
            f"[+] {label} -> {name}: snapshot for {arguments['date']} saved, "
            f"{len(arguments['positions'])} positions ({counts['added']} added, "
            f"{counts['changed']} changed, {counts['removed']} removed)"
        )

    return lines, failed


def run_push(
    export: Export,
    mapping: dict[str, str],
    token: str | None,
    lock: Path,
    http_factory: Callable[[], httpx.Client] = local_http,
    alive: Callable[[int], bool] = _alive_and_ours,
) -> tuple[list[str], bool]:
    """
    Find Wealthfolio, and push to it if it is there.

    Wealthfolio not running is reported and is not a failure: it is a desktop
    app, closed on most nights it is not being looked at, and the files are
    written either way. A missing or refused token is a failure, because the
    operator asked for this by naming accounts and it can never work as set up.
    :param export: The export, already built and written
    :param mapping: StonkSmith label to Wealthfolio account name
    :param token: The Personal Access Token, or None
    :param lock: Wealthfolio's lock file
    :param http_factory: Builds the HTTP client
    :param alive: Whether a pid is running as this user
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
        return [f"[-] No Wealthfolio token is stored; {SETUP_HINT}"], True

    try:
        port: int = read_port(lock=lock, alive=alive)

    except NotRunning as e:
        return [f"[*] Not pushed: {e}. The files above are current."], False

    with http_factory() as http:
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
            return [*lines, f"[-] {e}"], True

        except (McpError, httpx.HTTPError) as e:
            return [*lines, f"[-] Wealthfolio's MCP server failed: {e}"], True

    return [*lines, *pushed], failed
