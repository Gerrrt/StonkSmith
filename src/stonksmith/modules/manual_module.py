# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""
Mark hand-kept accounts at a published close.

The module for accounts no program can reach: a plan portal with no API, no
scrapeable page and no export, whose only way out is a transfer that has not
opened. The operator supplies a unit count once; this multiplies it by the
market's own price every run.

**Nothing here invents a value.** Every mark is a configured count times a
published close, and both halves are reported -- the count with the date it was
true, the price with the date it was struck. An account whose symbol had no
price is skipped and said out loud rather than written at zero, which is the one
failure that would look like a number instead of an error and would drag a real
balance to nothing in the net worth series.

The account's ``as_of`` is the *price* date, not the run's clock and not the
unit date. That is the same answer every other view gives to "what date is this
value for", and it is what makes a manual account age visibly alongside scraped
ones: a stale price shows up in `stale` exactly as a stale scrape does.

**Lines sharing a name are one account**, written as one snapshot with a holding
per symbol, so a fund and a gifted share in it make one total. The total needs
every one of its prices: short of one, the account is skipped like any other
with no price, because a total missing a holding reads as a loss. Its ``as_of``
is the oldest of those prices, the only date the whole of it is true for.

**An account on a recurring schedule can close its own gap.** A unit count is
short by every deposit since it was typed, which for an account funded monthly
-- a Trump Account set up in the app is the case this was written for -- is a
mark that drifts low every month. Where [MANUAL] contributions states the
schedule, each deposit since the count is priced at the close on the day it
posted and written as its own holding, the way TSP writes its accrual: two rows
that sum to the value, so how much of it is an estimate stays visible
everywhere the value is. The deposit buys the first symbol the account lists.
"""

import datetime as dt
from typing import Any, ClassVar

from stonksmith.etc.config import (
    ManualContribution,
    ManualHolding,
    manual_account_key,
    manual_holdings_by_account,
)
from stonksmith.etc.connection import Connection
from stonksmith.etc.context import Context, SnapshotDbProtocol
from stonksmith.etc.portfolio_sheet import sync
from stonksmith.etc.records import AccountIdentity, Holding
from stonksmith.helpers.normalize import format_units
from stonksmith.helpers.quotes import value_of
from stonksmith.helpers.schedule import posting_dates


class StonkSmithModule:
    """Value each configured account and record a snapshot."""

    # Lowercase, like every other bundled module: ModuleLoader keys the
    # registry on this attribute and lowercases what -M is given, so a
    # capitalised name is a module that lists but cannot be run.
    name: str = "manual"
    description: str = "Mark hand-kept accounts at a published close"
    supported_brokers: ClassVar[list[str]] = ["manual"]
    opsec_safe: bool = True
    multiple_hosts: bool = False

    def __init__(
        self,
        context: Context | None = None,
        module_options: dict[str, Any] | None = None,
    ) -> None:
        self.context: Context | None = context
        self.module_options: dict[str, Any] | None = module_options

    def options(self, context: Context, module_options: dict[str, Any]) -> None:
        """
        No module options. Configuration is the [MANUAL] section.
        :param context: The run context
        :param module_options: Ignored
        """

    def on_login(self, context: Context, connection: Connection) -> bool | None:
        """
        Write one snapshot per configured account, with a holding per symbol.

        Returns False when nothing was written, which is what makes a scheduled
        run exit non-zero. A manual broker that silently records nothing is
        worse than one that fails: the account simply stops appearing, and a
        total short by it looks exactly like a total.
        :param context: The run context, carrying the database
        :param connection: The manual broker, carrying the loaded prices
        :return: False when no account could be valued
        :rtype: bool | None
        """

        db = context.db

        if not isinstance(db, SnapshotDbProtocol):
            # The same check tsp_module makes, and the same reason: a database
            # written against the older contract has no snapshot tables, and
            # saying so beats an AttributeError three frames down. There is no
            # save_account_data fallback here -- that path stores a *balance*
            # as text, which is precisely the rotting number this broker exists
            # to avoid storing.
            context.log.fail(
                msg=(
                    "DB contract violation: context.db does not implement "
                    "save_snapshot, so a manual account cannot be recorded. "
                    "Re-run any broker sync to build the newer tables."
                )
            )
            return False

        today: dt.date = dt.datetime.now(tz=dt.UTC).date()
        # One stamp for every account in the run. scraped_at is half the
        # snapshot key, so two accounts marked a second apart would be two runs
        # to every reader of the table -- and the net worth axis would place
        # them on the same date anyway.
        scraped_at: str = dt.datetime.now(tz=dt.UTC).strftime("%Y-%m-%d %H:%M:%S")

        accounts: list[ManualHolding] = list(getattr(connection, "accounts", []))
        contributions: Any = getattr(connection, "contributions", None)

        # Typed rather than merely truthy, for the reason tsp_module gives: a
        # connection is duck-typed, so "has the attribute" says nothing about
        # what is in it, and a broker that loaded no schedule must reach the
        # same answer as one with no such attribute at all.
        if not isinstance(contributions, dict):
            contributions = {}
        written: int = 0

        # Read off the connection rather than typed onto it. Connection is the
        # shared base every broker's class extends and it knows nothing about
        # prices; widening it for one broker would put a quote feed in the
        # contract every other broker has to satisfy.
        priced = getattr(connection, "priced", None)

        if not callable(priced):
            context.log.fail(msg="The manual broker loaded no prices.")
            return False

        stored: dict[str, tuple[int, str]] = self.stored_accounts(db=db)
        named: set[str] = set()

        for name, held in manual_holdings_by_account(accounts).items():
            key: str = manual_account_key(holdings=held, stored=stored)
            # Before the price check: an account skipped for want of a price
            # still has its line, and must not be reported as left over.
            named.add(key)
            marks: list[tuple[dt.date, Holding]] | None = self.mark(
                held=held, priced=priced, today=today
            )

            if marks is None:
                # Skipped rather than written at zero or short of a holding.
                # Already reported by verify_access, so this stays quiet rather
                # than saying it twice.
                continue

            holdings: list[Holding] = [holding for _, holding in marks]
            when: dt.date = min(day for day, _ in marks)

            estimated: Holding | None = self.estimate(
                context=context,
                held=held[0],
                contribution=contributions.get(name),
                priced=priced,
                price=holdings[0].price or 0.0,
                today=today,
            )

            if estimated is not None:
                # Beside the symbol it buys, not after the account's others.
                holdings.insert(1, estimated)

            value: float = sum(holding.value or 0.0 for holding in holdings)

            db.save_snapshot(
                account=AccountIdentity(
                    account_key=key,
                    display_name=name,
                    source="manual",
                    kind="INVESTMENT",
                    currency="USD",
                ),
                scraped_at=scraped_at,
                # The price's date, not the run's. What this value is *for* is
                # the day the market last struck a price, which is what every
                # other view means by As Of. The oldest, where they differ: a
                # newer one would hide that part of the total had gone stale.
                as_of=when.isoformat(),
                value=value,
                currency="USD",
                holdings=holdings,
                # Deliberately none. A movement is a fact about money changing
                # hands and this module observes no movements -- it prices a
                # count. Writing the deposits that produced that count would be
                # inventing a log from a configuration line.
                transactions=[],
            )

            parts: str = " + ".join(
                f"{holding.units:,.6f} {holding.symbol}"
                + (" estimated" if holding is estimated else "")
                + f" x ${holding.price:,.4f}"
                for holding in holdings
            )
            context.log.success(msg=f"{name}: {parts} = ${value:,.2f} as of {when}")
            written += 1

        # A line that would not parse may be the one naming the account, and
        # the advice below has no undo.
        if not getattr(connection, "refused", None):
            self.report_leftovers(context=context, stored=stored, named=named)

        if not written:
            context.log.fail(msg="No manual account could be valued; nothing written.")
            return False

        sync(context=context)
        return True

    @staticmethod
    def mark(
        held: list[ManualHolding], priced: Any, today: dt.date
    ) -> list[tuple[dt.date, Holding]] | None:
        """
        Every holding in one account at its newest close.
        :param held: The account's holdings, in configured order
        :param priced: The broker's price lookup, (held, day) to (date, close)
        :param today: The run date
        :return: (price date, holding) in the same order, or None when any one of
            them has no price
        :rtype: list[tuple[dt.date, Holding]] | None
        """

        marks: list[tuple[dt.date, Holding]] = []

        for one in held:
            found: tuple[dt.date, float] | None = priced(held=one, day=today)

            if found is None:
                return None

            when, price = found
            marks.append(
                (
                    when,
                    Holding(
                        symbol=one.symbol,
                        units=one.units,
                        price=price,
                        value=value_of(units=one.units, price=price),
                        cost_basis=one.cost_basis,
                        currency="USD",
                        # The two dates that differ, carried separately for the
                        # reason TSP carries them: the price is today's and the
                        # count is as old as the last time anybody typed it.
                        units_as_of=one.units_as_of,
                    ),
                )
            )

        return marks

    @staticmethod
    def stored_accounts(db: Any) -> dict[str, tuple[int, str]]:
        """
        The accounts earlier runs wrote, by key.

        Asked for rather than assumed: a broker package may ship its own
        database, and one that cannot answer costs this run the leftover check
        and nothing else.
        :param db: The open database
        :return: Account key to (id, display name)
        :rtype: dict[str, tuple[int, str]]
        """

        reader = getattr(db, "get_account_keys", None)

        if not callable(reader):
            return {}

        rows: Any = reader()

        return {key: (account_id, name) for account_id, key, name in rows}

    @staticmethod
    def report_leftovers(
        context: Context, stored: dict[str, tuple[int, str]], named: set[str]
    ) -> None:
        """
        Name each stored account that no [MANUAL] line writes any more.

        Every reader takes an account's newest snapshot however old it is, so
        an account folded into another, or renamed, is counted twice from the
        day its line went. Said rather than removed, because deleting has no
        undo and only the operator knows the line is gone on purpose.
        :param context: Logging
        :param stored: What the database held before this run
        :param named: The keys the config still names
        :return: None
        """

        for key, (account_id, name) in stored.items():
            if key in named:
                continue

            context.log.highlight(
                msg=(
                    f"{name!r} ({key}) has no [MANUAL] accounts line any more, but "
                    "its last value is still counted in every total. If it was "
                    "renamed, closed or moved into another account, remove it: "
                    "run `stonksmithdb`, then `broker manual`, then "
                    f"`delete account {account_id}`."
                )
            )

    @staticmethod
    def estimate(
        context: Context,
        held: ManualHolding,
        contribution: ManualContribution | None,
        priced: Any,
        price: float,
        today: dt.date,
    ) -> Holding | None:
        """
        The units the stated schedule bought since the count was last true.

        Each deposit is converted at the close on or before the day it posted,
        then valued at today's price like the rest of the account. What was paid
        is known exactly -- it is the schedule -- so it rides on the row as the
        cost basis, which lets the estimate report a real gain rather than a
        dash.

        Returns None rather than failing on every path that cannot produce an
        estimate. The anchored mark is correct arithmetic on its own; an
        estimate that cannot be made must cost the estimate, and say so.
        :param context: Logging
        :param held: The holding the deposit buys, the account's first
        :param contribution: Its recurring deposit, or None when it has none
        :param priced: The broker's price lookup, (held, day) to (date, close)
        :param price: The close the account is being marked at today
        :param today: The run date
        :return: One holding for the estimated units, or None when there is nothing
            to add
        :rtype: Holding | None
        """

        if contribution is None:
            return None

        try:
            start: dt.date = dt.date.fromisoformat(held.units_as_of)

        except ValueError:
            context.log.highlight(
                msg=(
                    f"{held.name}: unreadable units_as_of {held.units_as_of!r}, "
                    "so deposits since it cannot be counted. Expected YYYY-MM-DD."
                )
            )
            return None

        units: float = 0.0
        spent: float = 0.0
        last: dt.date | None = None

        for when in posting_dates(start=start, end=today, day=contribution.day):
            found: tuple[dt.date, float] | None = priced(held=held, day=when)

            if found is None or found[1] <= 0:
                # Said, never counted as a month with no deposit in it: a silent
                # zero understates the account by exactly what nobody was told.
                context.log.highlight(
                    msg=(
                        f"{held.name}: no published {held.symbol} close on or "
                        f"before {when}, so that deposit is not counted."
                    )
                )
                continue

            bought: float = contribution.amount / found[1]
            context.log.display(
                msg=(
                    f"  {when}: ${contribution.amount:,.2f} at ${found[1]:,.4f} "
                    f"({found[0]}) = {format_units(bought)} units"
                )
            )
            units += bought
            spent += contribution.amount
            last = when

        if last is None:
            return None

        context.log.success(
            msg=(
                f"{held.name}: deposits since {held.units_as_of} come to "
                f"${spent:,.2f} = {format_units(units)} estimated units"
            )
        )

        return Holding(
            symbol=held.symbol,
            name=f"{held.symbol} (estimated contributions since {held.units_as_of})",
            units=units,
            price=price,
            value=value_of(units=units, price=price),
            cost_basis=spent,
            currency="USD",
            # Through the last deposit it could price, not the run date: a
            # skipped month is not in the number.
            units_as_of=last.isoformat(),
        )
