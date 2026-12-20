# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""Sync the Monarch accounts named in [MONARCH] accounts.

Selection lives in a module-level function, as it does for SnapTrade, so every
reason an account is skipped can be tested with plain dictionaries.

The hazards, in the order they bite:

* Monarch aggregates everything. An account SnapTrade already reads would be
  written twice, so nothing syncs that [MONARCH] accounts does not name.
* A connection that needs reconnecting does not fail. Monarch keeps serving the
  last balance it holds, so a sync that ignored connection health would record
  a frozen number as today's, every night, and say nothing.
* A name in config that Monarch does not return -- renamed in Monarch, or
  mistyped -- would otherwise produce no output at all for that account.
* An account Monarch holds by hand has no connection and no sync time, so its
  freshness cannot be known; it is skipped rather than dated today.
* A connection that reports only a market value leaves the positions to be
  typed into Monarch by hand, and they drift. [MONARCH] shares_from_balance
  names a one-fund account whose shares are then the balance over the price.

Every skip is reported.
"""

import dataclasses
import datetime as dt
from typing import Any, ClassVar

from stonksmith.etc.connection import Connection
from stonksmith.etc.context import Context, SnapshotDbProtocol
from stonksmith.etc.health import need_person
from stonksmith.etc.portfolio_sheet import sync
from stonksmith.etc.records import AccountIdentity, Holding
from stonksmith.helpers.normalize import to_amount, to_iso_date

#: The words a skip reason carries when an account's connection is broken. One
#: constant, so on_login can tell that reason from the others without a second
#: health check that could disagree with select_accounts about which accounts
#: it skipped.
NEEDS_RECONNECT: str = "its Monarch connection needs reconnecting"


def flag_reconnects(skipped: list[str]) -> None:
    """
    Tell etc/health.py when a skip needs a person rather than a retry.
    :param skipped: The skip reasons select_accounts returned
    """

    # Not a failure while other accounts still sync, which is exactly why
    # it is said here: the run exits 0, and the account only goes stale a
    # week from now. etc/health.py turns this into tonight's alert.
    if any(NEEDS_RECONNECT in reason for reason in skipped):
        need_person(
            reason=(
                "A Monarch connection needs reconnecting: open Monarch and "
                "reconnect the institution it flags."
            )
        )


def sync_times(connections: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """
    Per account id: its institution, when it last synced, and whether its
    connection is healthy.
    :param connections: GetConnectionHealth's connections
    :return: Health keyed by Monarch account id
    :rtype: dict[str, dict[str, Any]]
    """

    found: dict[str, dict[str, Any]] = {}

    for connection in connections:
        broken: bool = bool(
            connection.get("needs_reconnect") or connection.get("sync_disabled")
        )

        # A list or nothing: Monarch's answer is not this process's to trust,
        # and ``or []`` passes a number or ``true`` straight to the ``for``,
        # where one malformed connection failed the sync of every account.
        listed: Any = connection.get("accounts")

        for account in listed if isinstance(listed, list) else []:
            if not isinstance(account, dict) or not account.get("account_id"):
                continue

            found[str(object=account["account_id"])] = {
                "institution": str(
                    object=account.get("institution")
                    or connection.get("institution_name")
                    or ""
                ),
                "synced": account.get("last_synced_at"),
                "broken": broken,
            }

    return found


def select_accounts(
    wanted: list[str],
    accounts: list[dict[str, Any]],
    health: dict[str, dict[str, Any]],
    *,
    now: dt.datetime,
    max_age_days: int,
    allow_stale: bool,
) -> tuple[list[dict[str, Any]], list[str]]:
    """
    The configured accounts that are safe to record, and why the rest are not.
    :param wanted: [MONARCH] accounts
    :param accounts: GetAccounts' accounts for those names
    :param health: sync_times() of every connection
    :param now: The current time, timezone-aware
    :param max_age_days: Oldest sync accepted
    :param allow_stale: Record an old sync anyway; a broken connection still
        is not
    :return: (accounts to record, each with its health merged in; reasons)
    :rtype: tuple[list[dict[str, Any]], list[str]]
    """

    by_name: dict[str, dict[str, Any]] = {
        str(object=account.get("name") or ""): account for account in accounts
    }
    rows: list[dict[str, Any]] = []
    skipped: list[str] = []

    for name in wanted:
        account: dict[str, Any] | None = by_name.get(name)

        if account is None:
            skipped.append(
                f"{name}: named in [MONARCH] accounts but Monarch returned no "
                "account by that name. Check the spelling against Monarch."
            )
            continue

        state: dict[str, Any] = health.get(str(object=account.get("id") or "")) or {}

        if state.get("broken"):
            skipped.append(
                f"{name}: {NEEDS_RECONNECT}, so the "
                "balance Monarch holds is frozen. Reconnect it in Monarch."
            )
            continue

        synced: str | None = to_iso_date(state.get("synced"))

        if synced is None:
            if not allow_stale:
                skipped.append(
                    f"{name}: Monarch reports no sync time for it, so how old its "
                    "balance is cannot be known. --allow-stale records it anyway."
                )
                continue

        else:
            age: int = (now.date() - dt.date.fromisoformat(synced)).days

            # A sync dated after today is not fresh, it is unknowable, and it
            # used to pass as fresher than any real one: a negative age is
            # never greater than max_age_days, so a clock or a payload that
            # said 2999 held the stale check open for good. A day of grace,
            # because Monarch's stamp and this clock need not share a midnight.
            if age < -1 and not allow_stale:
                skipped.append(
                    f"{name}: Monarch dates its last sync {synced}, which has not "
                    "happened yet, so how old its balance is cannot be known. "
                    "--allow-stale records it anyway."
                )
                continue

            if age > max_age_days and not allow_stale:
                skipped.append(
                    f"{name}: Monarch last synced it {synced}, {age} days ago. "
                    "--allow-stale records it anyway."
                )
                continue

        rows.append(
            {
                **account,
                "institution": state.get("institution")
                or str(object=account.get("institution") or ""),
                "synced": synced,
            }
        )

    return rows, skipped


def account_holdings(
    investments: list[dict[str, Any]], account_id: str
) -> list[Holding]:
    """
    One account's positions, out of GetInvestments' per-security list.

    GetInvestments groups by security and splits each across accounts under
    ``account_holdings``; the split is what belongs to this account. The price
    is the security's, which is the same in every account.
    :param investments: GetInvestments' investments
    :param account_id: The Monarch account id
    :return: The account's holdings
    :rtype: list[Holding]
    """

    found: list[Holding] = []

    for investment in investments:
        price: float | None = to_amount(investment.get("price"))
        # Outside on_login's try: a number here ended the run after some
        # accounts were written and before the rest were.
        shares: Any = investment.get("account_holdings")

        for share in shares if isinstance(shares, list) else []:
            if not isinstance(share, dict):
                continue

            if str(object=share.get("account_id") or "") != account_id:
                continue

            found.append(
                Holding(
                    symbol=str(object=investment.get("ticker") or "") or None,
                    name=str(object=investment.get("name") or "") or None,
                    units=to_amount(share.get("quantity")),
                    price=price,
                    value=to_amount(share.get("value")),
                )
            )

    return found


#: Decimal places a share count worked out from a balance is rounded to. Funds
#: report shares to three, and a balance to the cent cannot say more: at any
#: price under $10 a cent is more than a thousandth of a share.
SHARE_PLACES: int = 3


def shares_from_balance(
    holdings: list[Holding], balance: float | None
) -> tuple[list[Holding], str | None]:
    """
    One fund's position, with its shares taken from the account's balance.

    For an account Monarch knows only by its value, the balance is right and
    the hand-typed share count is not. When the account holds exactly one
    priced fund, the balance is that fund and nothing else, so its shares are
    the balance over the price. Anything else -- no balance, two positions,
    cash beside the fund, no price -- cannot be split from one number, and the
    positions are left as Monarch has them, with the reason.
    :param holdings: The account's positions, from ``account_holdings``
    :param balance: Monarch's balance for it
    :return: (the positions to record; why they were left alone, or None)
    :rtype: tuple[list[Holding], str | None]
    """

    if balance is None or balance <= 0:
        return holdings, "Monarch gave no balance to work from"

    if len(holdings) != 1:
        return holdings, (
            f"it holds {len(holdings)} positions, and one balance can only be one fund"
        )

    (fund,) = holdings

    if fund.price is None or fund.price <= 0:
        return holdings, "Monarch gave no price for its fund"

    return [
        dataclasses.replace(
            fund, units=round(balance / fund.price, SHARE_PLACES), value=balance
        )
    ], None


class MonarchModule:
    """Record the Monarch accounts [MONARCH] accounts names."""

    name: str = "monarch"
    description: str = "Sync the Monarch accounts named in [MONARCH] accounts"
    supported_brokers: ClassVar[list[str]] = ["monarch"]

    def __init__(self) -> None:
        self.export_format: str = "print"

    def options(
        self, context: Context | None, module_options: dict[str, Any] | None = None
    ) -> None:
        """No -o options; freshness is a broker flag."""

        del context

        self.export_format = (module_options or {}).get("EXPORT", "print")

    @staticmethod
    def identity(row: dict[str, Any]) -> AccountIdentity:
        """
        Who an account is. Keyed on Monarch's id rather than its name, because
        the name is free text the operator can edit in Monarch at any time, and
        a rename must not start a second account's history.
        :param row: A selected account
        :return: The identity
        :rtype: AccountIdentity
        """

        return AccountIdentity(
            account_key=f"monarch:{row.get('id')}",
            display_name=str(object=row.get("name") or ""),
            source=str(object=row.get("institution") or "Monarch"),
            external_id=str(object=row.get("id") or "") or None,
            kind=str(object=row.get("type") or "") or None,
            currency="USD",
        )

    def on_login(self, context: Context, connection: Connection) -> bool:
        """
        Read, select and record the configured accounts.
        :return: False when nothing reached the database
        :rtype: bool
        """

        from stonksmith.etc.config import (
            get_monarch_accounts,
            get_monarch_shares_from_balance,
        )

        wanted: list[str] = get_monarch_accounts()
        derived: set[str] = set(get_monarch_shares_from_balance())

        if not wanted:
            context.log.fail(
                msg=(
                    "[MONARCH] accounts names no account, so nothing is synced. "
                    "Add the Monarch account names to sync, one per line, in "
                    "~/.stonksmith/stonksmith.conf."
                ),
            )
            return False

        # Any, because the methods below are the Monarch broker's own and the
        # check just after this is what stands behind calling them.
        broker: Any = connection
        needed = ("fetch_connections", "fetch_accounts", "fetch_investments")

        if not all(callable(getattr(broker, name, None)) for name in needed):
            context.log.fail(
                msg=f"This module needs the Monarch broker, not {connection.broker}."
            )
            return False

        try:
            health = sync_times(connections=broker.fetch_connections())
            accounts = broker.fetch_accounts(names=wanted)

        except Exception as e:
            context.log.fail(msg=f"Could not read accounts from Monarch: {e}")
            return False

        rows, skipped = select_accounts(
            wanted,
            accounts,
            health,
            now=dt.datetime.now(tz=dt.UTC),
            max_age_days=int(getattr(context.args, "max_age_days", 3)),
            allow_stale=bool(getattr(context.args, "allow_stale", False)),
        )

        for reason in skipped:
            context.log.fail(msg=reason)

        flag_reconnects(skipped=skipped)

        if not rows:
            context.log.fail(msg="No Monarch account to record. Nothing was written.")
            return False

        try:
            investments: list[dict[str, Any]] = broker.fetch_investments(
                names=[str(object=row.get("name")) for row in rows]
            )
            holdings_read: bool = True

        except Exception as e:
            # The balances still stand on their own; only the split is lost.
            context.log.fail(
                msg=f"Could not read holdings from Monarch: {e}. Balances are "
                "still recorded."
            )
            investments = []
            holdings_read = False

        db: Any = context.db

        if not isinstance(db, SnapshotDbProtocol):
            context.log.fail(
                msg="DB contract violation: context.db cannot save snapshots."
            )
            return False

        context.log.success(msg=f"Syncing {len(rows)} Monarch account(s)")
        timestamp: str = dt.datetime.now(tz=dt.UTC).strftime("%Y-%m-%d %H:%M:%S")

        for row in rows:
            holdings: list[Holding] = (
                account_holdings(investments, str(object=row.get("id") or ""))
                if holdings_read
                else []
            )

            if holdings_read and str(object=row.get("name") or "") in derived:
                holdings, why = shares_from_balance(
                    holdings, to_amount(row.get("balance"))
                )

                if why is not None:
                    context.log.fail(
                        msg=(
                            f"{row.get('name')}: shares not worked out from its "
                            f"balance, because {why}. Monarch's are recorded."
                        )
                    )

            db.save_snapshot(
                account=self.identity(row=row),
                scraped_at=timestamp,
                # Monarch's balance, which includes cash the holdings do not.
                value=to_amount(row.get("balance")),
                currency="USD",
                as_of=row.get("synced"),
                raw_value=str(object=row.get("balance")),
                holdings=holdings,
            )
            context.log.display(
                msg=(
                    f"{row.get('institution')} / {row.get('name')}: "
                    f"{len(holdings)} holding(s), synced by Monarch "
                    f"{row.get('synced') or 'at an unknown time'}"
                )
            )

        if sync(context=context):
            context.log.success(msg="Monarch sync complete.")
        else:
            context.log.success(
                msg="Monarch balances saved locally; the dashboard was not updated."
            )

        return True
