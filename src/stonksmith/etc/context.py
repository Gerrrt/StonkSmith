"""
Context module
"""

import configparser
from argparse import Namespace
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from stonksmith.etc.logger import StonkSmithAdapter
from stonksmith.etc.paths import stonksmith_path
from stonksmith.etc.records import AccountIdentity, Holding, Transaction

#: Re-exported so a module author has one import for everything it hands the
#: database: `from etc.context import Context, AccountIdentity, Holding`.
__all__ = [
    "AccountIdentity",
    "BrokerDbProtocol",
    "BrokerProtocol",
    "Context",
    "Holding",
    "ModuleProtocol",
    "PortfolioDbProtocol",
    "SnapshotDbProtocol",
    "SnapshotReadDbProtocol",
    "Transaction",
]


@runtime_checkable
class ModuleProtocol(Protocol):
    """
    What every module class declares, whatever else it does.

    Only the three attributes that are read *about* a module rather than *by*
    it. The login handlers are deliberately absent: a module supplies
    ``on_login`` or ``on_admin_login`` and needs only one, which a Protocol
    cannot say, so Connection.call_modules() keeps asking with hasattr and
    ModuleLoader.module_is_sane() keeps being the gate that rejects neither.
    """

    name: str
    description: str
    supported_brokers: list[str]


@runtime_checkable
class BrokerProtocol(Protocol):
    """
    What main.py builds and the runner submits to the thread pool.

    ``__call__`` returns ``bool | None`` rather than ``bool`` because None has
    always meant success for a broker under ~/.stonksmith/brokers that declares
    ``broker_flow() -> None``. runner._collect() already documents that and
    tests ``is not False``; narrowing here would contradict it.
    """

    name: str
    module: list[ModuleProtocol]

    def __call__(
        self, args: Namespace, db: BrokerDbProtocol, host: str | None = ...
    ) -> bool | None: ...


@runtime_checkable
class BrokerDbProtocol(Protocol):
    """
    Structural interface that every broker database must satisfy.
    """

    def get_credentials(
        self, filter_term: str | None = None
    ) -> list[tuple[str, ...]]: ...

    def save_account_data(
        self, account_name: str | None, balance: str | None, timestamp: str
    ) -> None: ...

    def shutdown_db(self) -> None: ...


@runtime_checkable
class SnapshotDbProtocol(BrokerDbProtocol, Protocol):
    """
    A database that keeps history, rather than one balance per account.

    Deliberately a second protocol rather than three more methods on
    BrokerDbProtocol. Modules under ~/.stonksmith/modules were written against
    the smaller one, and a database that only implements it is not broken -- it
    just predates account history. Modules test for this one and fall back, the
    same way they already test for save_account_data itself.
    """

    def save_snapshot(
        self,
        account: AccountIdentity,
        scraped_at: str,
        value: float | None,
        currency: str = "USD",
        as_of: str | None = None,
        raw_value: str | None = None,
        holdings: Sequence[Holding] = (),
        transactions: Sequence[Transaction] = (),
    ) -> int: ...

    def save_transactions(
        self,
        account: AccountIdentity,
        timestamp: str,
        rows: Sequence[Transaction],
    ) -> int: ...


@runtime_checkable
class SnapshotReadDbProtocol(SnapshotDbProtocol, Protocol):
    """
    A database whose history can be read back, not only written to.

    A third protocol for the same reason there is a second one. Every protocol
    above this is about handing the database something; this is the first that
    asks for anything back, and a database that cannot answer is not broken --
    it just cannot serve a module that values a position from what a previous
    run observed. Modules test for this one and fall back, as they already do
    for SnapshotDbProtocol.

    What wants it: a broker whose session cannot be reused. A unit count does
    not change between deposits, and a published price needs no login, so a
    module can value today's position from the units a previous signed-in run
    observed. Reading those back is the one thing a write-only interface cannot
    provide. The `ally` module was the first to rely on this; it went in 2.0
    and the protocol stays, because the need is not specific to Ally.
    """

    def get_snapshots(
        self, account_id: int | None = None, limit: int | None = 100
    ) -> list[tuple[Any, ...]]: ...

    def get_holdings(
        self, snapshot_id: int | None = None, limit: int | None = 500
    ) -> list[tuple[Any, ...]]: ...


@runtime_checkable
class PortfolioDbProtocol(Protocol):
    """
    A database that can describe its current state by account identity.

    The interface etc.portfolio reads through. Unlike the three above, this one
    does not extend the chain -- it stands alone, and deliberately. Those are
    layered because a *module* holds one database and asks how much of the
    contract it supports before deciding what to write. Nothing here writes. A
    reader that demanded save_snapshot in order to answer a question about
    balances would be asking for a capability it never uses, and would shut out
    exactly the read-only consumers this exists to serve.

    Also distinct from SnapshotReadDbProtocol, which asks what a *particular*
    snapshot held so a module can reprice it. This asks what every account is
    worth *now*, keyed on the identity that survives a display name changing --
    which is what a view spanning several brokers has to join on.

    Widened rather than layered when transactions gained a row shape, which is
    the opposite of what the three protocols above did. They are layered because
    a module holds one database and asks how much of the contract it supports
    before deciding what to write, so a database that answers less is not broken.
    This one is consumed by exactly one reader, which needs every answer to
    render the sheet at all -- a "transactions optional" branch there would be a
    fallback into the silence etc.portfolio exists to prevent.

    Widened again, on the same argument, when the account series gained a row
    shape. get_account_history is what get_current_accounts would be with its
    newest-snapshot restriction taken off, and a reader that could not ask for
    it would render a net worth tab with today on it and nothing behind.

    And once more for get_holdings_history, which stands to get_current_holdings
    exactly as get_account_history stands to get_current_accounts: the same
    columns with the newest-snapshot restriction lifted. The brief's per-position
    trend needs it, and a reader that could not ask would be left inferring a
    position's history from the account totals that contain it.
    """

    def get_current_accounts(self) -> list[tuple[Any, ...]]: ...

    def get_current_holdings(self) -> list[tuple[Any, ...]]: ...

    def get_current_transactions(self) -> list[tuple[Any, ...]]: ...

    def get_account_history(self) -> list[tuple[Any, ...]]: ...

    def get_holdings_history(self) -> list[tuple[Any, ...]]: ...


class Context:
    """
    Context class
    """

    def __init__(
        self,
        db: BrokerDbProtocol,
        logger: StonkSmithAdapter,
        args: Namespace,
        active_username: str | None = None,
        active_password: str | None = None,
    ) -> None:
        self.args: Namespace = args
        self.db: BrokerDbProtocol = db
        self.log: StonkSmithAdapter = logger
        self.active_username: str | None = active_username
        self.active_password: str | None = active_password
        self.cli_usernames: list[str] = list(getattr(args, "username", []))
        self.cli_passwords: list[str] = list(getattr(args, "password", []))

        self.home_dir = Path(stonksmith_path)
        self.log_folder_path: Path = self.home_dir / "logs"
        self.config_file: Path = self.home_dir / "stonksmith.conf"

        self.conf = configparser.ConfigParser()
        if self.config_file.exists():
            self.conf.read(filenames=str(object=self.config_file))

        self.local_ip = None
