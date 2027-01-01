# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""
Every account's positions and movements, as CSV files Wealthfolio imports.

``stonksmithdb wealthfolio [<directory>]`` writes these. StonkSmith stays the
engine -- the syncs, the harvest finder, the odds, the hardening -- and
Wealthfolio, a local desktop app, draws the charts. Nothing here talks to
Wealthfolio: it writes files in the format its CSV importer documents, and the
operator imports them. No network, no credentials, no plugin.

Two files per account, because Wealthfolio has two ways to track one:

* ``<account>.holdings.csv`` is a **Holdings-mode** snapshot:
  ``date,symbol,quantity,avgCost,currency``, with uninvested cash as a
  ``$CASH`` row. This is the one to use for nearly everything, because it
  needs no history: a 529 table, a TSP balance and a manual account have no
  trade log at all, and a snapshot is exactly what StonkSmith stores.
* ``<account>.activities.csv`` is a **Transactions-mode** log, written only for
  an account StonkSmith has movements for. Wealthfolio rebuilds holdings from
  it, so it is only right where the log is complete -- see docs/wealthfolio.md.

**Every row is checked against the format rather than trusted.** A movement
whose type means nothing to Wealthfolio, or that lacks a date, is left out and
counted by reason in what the command prints, rather than written as a row the
importer will flag or, worse, accept wrong. A holding with no symbol becomes
cash at its value, and says so: dropping it would make the Wealthfolio total
short by exactly that much with nothing to show why.

Like ``etc.harvest``, the module is a model and a writer: ``build_export`` takes
the portfolio and returns rows and findings, and only ``run`` touches disk.
"""

from __future__ import annotations

import contextlib
import csv
import io
import os
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from stonksmith.etc.permissions import OWNER_ONLY_DIR, OWNER_ONLY_FILE, restrict_dir
from stonksmith.etc.portfolio import account_label, as_date

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    from stonksmith.etc.portfolio import (
        AccountRow,
        HoldingRow,
        Portfolio,
        TransactionRow,
    )

#: Wealthfolio's Holdings-mode snapshot columns, in its documented order.
HOLDINGS_COLUMNS: tuple[str, ...] = (
    "date",
    "symbol",
    "quantity",
    "avgCost",
    "currency",
)

#: Its Transactions-mode columns. Named exactly as its fields are, because the
#: importer maps a column named like a field before one that only looks like it,
#: so these files need no mapping step at all.
ACTIVITY_COLUMNS: tuple[str, ...] = (
    "date",
    "symbol",
    "quantity",
    "activityType",
    "unitPrice",
    "currency",
    "fee",
    "amount",
)

#: The symbol a Holdings-mode snapshot gives uninvested cash.
CASH_SYMBOL: str = "$CASH"

#: Cash below this is rounding between a balance and its positions, not money.
CASH_SLACK: float = 0.01

#: Activity types, by the words a source's type is made of. Checked in this
#: order, and the order is load-bearing: "Dividend Tax" is a TAX, not a
#: DIVIDEND, and "Contribution Fee" is a FEE, not a DEPOSIT. Whole words, not
#: substrings -- "FOREIGN" contains "REI", and a substring match once read a
#: withholding as a reinvestment.
#:
#: **A reinvestment is a plain BUY**, not Wealthfolio's DIVIDEND/DRIP. Sources
#: that report one -- SnapTrade's REI beside its DIVIDEND -- report the cash
#: dividend as its own row, and Wealthfolio's DRIP records the income a second
#: time. Its own CSV guide says the same: a dividend plus a buy, or one DRIP,
#: never both.
KINDS: tuple[tuple[str, frozenset[str]], ...] = (
    ("TAX", frozenset({"TAX", "WITHHOLDING", "WITHHELD"})),
    ("FEE", frozenset({"FEE", "FEES", "COMMISSION", "CHARGE"})),
    ("SELL", frozenset({"SELL", "SOLD", "SALE", "REDEMPTION", "REDEEM"})),
    (
        "BUY",
        frozenset({"BUY", "BOUGHT", "PURCHASE", "REI", "REINVEST", "REINVESTMENT"}),
    ),
    ("DIVIDEND", frozenset({"DIVIDEND", "DIVIDENDS", "DISTRIBUTION", "CDIV"})),
    ("INTEREST", frozenset({"INTEREST", "INT"})),
    ("DEPOSIT", frozenset({"CONTRIBUTION", "DEPOSIT"})),
    ("WITHDRAWAL", frozenset({"WITHDRAWAL", "DISBURSEMENT"})),
)

#: Words that make a movement something these columns cannot say right, checked
#: before KINDS. A stock dividend pays shares, not cash, and "STOCK_DIVIDEND"
#: would otherwise read as a cash DIVIDEND; a split's amount is a ratio; a
#: transfer needs a cost basis no movement carries; an option event needs a
#: contract. Each is left out and counted, which is honest, rather than written
#: as a row Wealthfolio would accept and get wrong.
UNSUPPORTED: frozenset[str] = frozenset(
    {
        "STOCK",
        "SPLIT",
        "TRANSFER",
        "JOURNAL",
        "OPTION",
        "OPTIONEXPIRATION",
        "OPTIONASSIGNMENT",
        "OPTIONEXERCISE",
        "EXPIRATION",
        "ASSIGNMENT",
        "EXERCISE",
    }
)

#: Types that move shares and so need a unit count and a price.
TRADES: frozenset[str] = frozenset({"BUY", "SELL"})


@dataclass(slots=True)
class AccountExport:
    """One account's two files, before anything is written."""

    #: The "Source / Account" label, as every config setting names it.
    label: str

    #: The file stem: the label, made safe for a filename.
    stem: str

    holdings: list[list[str]] = field(default_factory=list)
    activities: list[list[str]] = field(default_factory=list)

    #: Why a movement was left out, and how many were.
    skipped: Counter[str] = field(default_factory=Counter)

    #: What the operator should know about this account's snapshot.
    notes: list[str] = field(default_factory=list)

    #: Symbol to the unit price StonkSmith valued it at, for every position
    #: whose parts all carried a value. Never written to a file: the push
    #: hands these to Wealthfolio for the assets it cannot price itself.
    prices: dict[str, float] = field(default_factory=dict)

    #: Symbols, upper-cased, that ``[WEALTHFOLIO] hand_priced`` says are funds
    #: with no market listing even though they look like tickers. The push
    #: creates and prices these itself, as it does a fund with a space in it.
    hand_priced: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class Export:
    """Every account's files, and what could not be read at all."""

    accounts: tuple[AccountExport, ...]

    #: (name, reason) for any broker that would not open. Its accounts are
    #: missing from the export, which makes the whole of it short.
    unreadable: tuple[tuple[str, str], ...] = ()


def number(value: float) -> str:
    """
    A figure as Wealthfolio's importer wants it: a plain decimal.

    No thousands separator and no exponent -- ``repr(1e-07)`` is ``1e-07``, which
    is a valid float to Python and an unparseable quantity to a CSV importer. Up
    to eight places, the precision Wealthfolio keeps for fractional shares, with
    trailing zeros dropped.
    :param value: The figure
    :return: Its text
    :rtype: str
    """

    text: str = f"{value:.8f}".rstrip("0").rstrip(".")

    return "0" if text in {"", "-0"} else text


def stem_of(label: str, taken: set[str]) -> str:
    """
    A filename for an account: its label, lowercase, with anything else a dash.

    Only letters, digits and dashes reach the filesystem, so a label cannot
    carry a path separator or a leading dot out of the export directory. Two
    labels that reduce to one name are told apart by a counter rather than one
    overwriting the other.
    :param label: The account's label
    :param taken: Stems already used, which this adds to
    :return: The stem
    :rtype: str
    """

    base: str = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-") or "account"
    stem: str = base
    counter: int = 2

    while stem in taken:
        stem = f"{base}-{counter}"
        counter += 1

    taken.add(stem)

    return stem


def snapshot_date(account: AccountRow) -> str:
    """
    The date an account's snapshot stands on: the source's own, else the run's.
    :param account: The account
    :return: An ISO date, or "" when neither is known
    :rtype: str
    """

    dated = as_date(as_of=account.as_of)

    if dated is not None:
        return dated.isoformat()

    return account.scraped_at[:10]


def holdings_rows(
    account: AccountRow,
    positions: Iterable[HoldingRow],
    cash: frozenset[str] = frozenset(),
    hand_priced: frozenset[str] = frozenset(),
) -> tuple[list[list[str]], list[str]]:
    """
    One account's Holdings-mode snapshot, and what the operator should know.

    Positions of one symbol are added together: a snapshot row is a position,
    and TSP's estimated contributions sit beside the recorded units as a second
    holding of the same fund. Their average cost is the total cost over the
    total units, and is left blank unless every part of it reported a cost.

    Whatever the account is worth beyond its positions is a ``$CASH`` row, so
    the Wealthfolio total is the StonkSmith total. A position whose symbol
    ``[WEALTHFOLIO] cash`` names, such as Fidelity's ``FCASH`` sweep, is part of
    that row rather than a holding: it is cash a broker reports as a position,
    and no exchange lists it.
    :param account: The account
    :param positions: Its newest snapshot's positions
    :param cash: Upper-cased symbols that are cash, from ``[WEALTHFOLIO] cash``
    :param hand_priced: Upper-cased symbols that are unlisted funds, from
        ``[WEALTHFOLIO] hand_priced``
    :return: (rows in HOLDINGS_COLUMNS order; notes)
    :rtype: tuple[list[list[str]], list[str]]
    """

    date: str = snapshot_date(account=account)
    units: dict[tuple[str, str], float] = {}
    costs: dict[tuple[str, str], float | None] = {}
    notes: list[str] = []
    invested: float = 0.0
    loose: float = 0.0

    for row in positions:
        symbol: str = (row.symbol or "").strip()
        invested += row.value or 0.0

        if symbol.upper() in cash:
            loose += row.value or 0.0
            continue

        if not symbol or row.units is None:
            loose += row.value or 0.0
            notes.append(
                f"a position with no {'symbol' if not symbol else 'unit count'} "
                "is counted as cash at its value"
            )
            continue

        key = (symbol, row.currency)
        units[key] = units.get(key, 0.0) + row.units
        known = costs.get(key, 0.0)
        costs[key] = (
            None if known is None or row.cost_basis is None else known + row.cost_basis
        )

        if not is_ticker(symbol) or symbol.upper() in hand_priced:
            notes.append(
                f"{symbol!r} is not a ticker, so Wealthfolio needs a manual "
                "price for it"
            )

    rows: list[list[str]] = []

    for (symbol, currency), quantity in sorted(units.items()):
        cost = costs[(symbol, currency)]
        average: str = number(cost / quantity) if cost is not None and quantity else ""
        rows.append([date, symbol, number(quantity), average, currency])

    uninvested: float = loose

    if account.value is not None:
        uninvested += account.value - invested

    if not rows and account.value is None:
        notes.append("no balance and no positions, so nothing was written")
        return [], notes

    if uninvested >= CASH_SLACK:
        rows.append(
            [date, CASH_SYMBOL, number(round(uninvested, 2)), "", account.currency]
        )

    elif uninvested <= -CASH_SLACK:
        notes.append(
            "its positions add up to more than its balance; no cash row was written"
        )

    return rows, notes


def is_ticker(symbol: str) -> bool:
    """
    Whether a symbol could be a market listing, as against a fund's name.

    TSP's ``C Fund`` and ``L 2050`` and a 529 portfolio's name have no market
    price anywhere, and all of them have a space in them; no exchange ticker
    does. That is the whole test, and it errs one way only: a fund code with no
    space reads as a ticker, so it is left to Wealthfolio's importer to
    confirm, which is the safe side. A plan's fund code that is no listing,
    such as a 529 portfolio's number, is named in ``[WEALTHFOLIO] hand_priced``
    instead, and the caller checks that list beside this.
    :param symbol: The symbol as the source gave it
    :return: False for a name with whitespace in it
    :rtype: bool
    """

    return not any(ch.isspace() for ch in symbol.strip())


def unit_prices(
    positions: Iterable[HoldingRow], cash: frozenset[str] = frozenset()
) -> dict[str, float]:
    """
    The unit price each symbol was valued at, from its value over its units.

    Positions of one symbol are added together, as ``holdings_rows`` adds
    them. A symbol any part of which has no value or no units gets no price,
    rather than a price from the parts that had one, which would be wrong by
    exactly the part left out.
    :param positions: One account's newest snapshot's positions
    :param cash: Upper-cased symbols that are cash, and so have no price
    :return: Symbol, as the source gave it, to its unit price
    :rtype: dict[str, float]
    """

    values: dict[str, float | None] = {}
    units: dict[str, float] = {}

    for row in positions:
        symbol: str = (row.symbol or "").strip()

        if not symbol or symbol.upper() in cash:
            continue

        known: float | None = values.get(symbol, 0.0)
        values[symbol] = (
            None
            if known is None or row.value is None or row.units is None
            else known + row.value
        )
        units[symbol] = units.get(symbol, 0.0) + (row.units or 0.0)

    return {
        symbol: value / units[symbol]
        for symbol, value in values.items()
        if value is not None and units[symbol] > 0 and value > 0
    }


def kind_of(tx_type: str | None) -> str | None:
    """
    The Wealthfolio activity type a source's movement type means, if any.
    :param tx_type: What the source called it
    :return: The activity type, or None when it means none of them
    :rtype: str | None
    """

    words: set[str] = set(re.findall(r"[A-Z]+", (tx_type or "").upper()))

    if words & UNSUPPORTED:
        return None

    for kind, markers in KINDS:
        if words & markers:
            return kind

    return None


def activity_rows(movement: TransactionRow) -> tuple[list[list[str]], str | None]:
    """
    The Wealthfolio activities one movement is, or why it is none.

    A contribution that bought units -- a 529 portal's "Contribution" with a
    fund and a unit count -- is two: the money arriving and the purchase it
    made. Written as one DEPOSIT, the account would show the cash forever and
    never the fund.
    :param movement: One movement
    :return: (rows in ACTIVITY_COLUMNS order; why it was skipped, or None)
    :rtype: tuple[list[list[str]], str | None]
    """

    kind: str | None = kind_of(tx_type=movement.tx_type)

    # Amounts are written without a sign, so interest paid would read as earned.
    if kind == "INTEREST" and (movement.value or 0.0) < 0:
        kind = "FEE"

    date: str = movement.traded_on or movement.processed_on or ""
    amount: float | None = None if movement.value is None else abs(movement.value)
    symbol: str = (movement.symbol or "").strip()
    units: float | None = None if movement.units is None else abs(movement.units)

    if kind is None:
        return [], f"type {movement.tx_type or '(none)'!r} has no Wealthfolio match"

    if not date:
        return [], "no date"

    bought: bool = kind == "DEPOSIT" and bool(symbol) and bool(units)

    if kind in TRADES or bought:
        if not symbol or not units or (movement.price is None and amount is None):
            return [], f"a {kind} with no symbol, units or price"

        price: float = (
            abs(movement.price)
            if movement.price is not None
            else (amount or 0.0) / units
        )
        trade: list[str] = [
            date,
            symbol,
            number(units),
            "BUY" if bought else kind,
            number(price),
            movement.currency,
            "",
            "" if amount is None else number(amount),
        ]

        if not bought:
            return [trade], None

        if amount is None:
            return [], "a contribution with no amount"

        cash: list[str] = [
            date,
            "",
            "",
            "DEPOSIT",
            "",
            movement.currency,
            "",
            number(amount),
        ]

        return [cash, trade], None

    if amount is None:
        return [], f"a {kind} with no amount"

    # Income keeps its symbol, so Wealthfolio credits the dividend to the fund.
    # Pure cash movements leave it blank, as its format asks.
    keep: bool = kind in {"DIVIDEND", "INTEREST", "TAX", "FEE"}

    return [
        [
            date,
            symbol if keep else "",
            "",
            kind,
            "",
            movement.currency,
            "",
            number(amount),
        ]
    ], None


def build_export(
    portfolio: Portfolio,
    cash: Iterable[str] = (),
    hand_priced: Iterable[str] = (),
) -> Export:
    """
    Every account's snapshot and log, ready to write.
    :param portfolio: What the workspace holds
    :param cash: Symbols that are cash a broker reports as a position
    :param hand_priced: Symbols that are funds with no market listing
    :return: The export
    :rtype: Export
    """

    positions: dict[tuple[str, str], list[HoldingRow]] = {}
    movements: dict[tuple[str, str], list[TransactionRow]] = {}

    for holding in portfolio.holdings:
        positions.setdefault((holding.broker, holding.account_key), []).append(holding)

    for movement in portfolio.transactions:
        movements.setdefault((movement.broker, movement.account_key), []).append(
            movement
        )

    sweep: frozenset[str] = frozenset(s.strip().upper() for s in cash)
    unlisted: frozenset[str] = frozenset(s.strip().upper() for s in hand_priced)
    taken: set[str] = set()
    exports: list[AccountExport] = []

    for account in sorted(portfolio.accounts, key=account_label):
        key = (account.broker, account.account_key)
        label: str = account_label(row=account)
        export = AccountExport(
            label=label,
            stem=stem_of(label=label, taken=taken),
            hand_priced=unlisted,
        )
        export.holdings, export.notes = holdings_rows(
            account=account,
            positions=positions.get(key, []),
            cash=sweep,
            hand_priced=unlisted,
        )
        export.prices = unit_prices(positions=positions.get(key, []), cash=sweep)

        for movement in sorted(
            movements.get(key, []),
            key=lambda row: (row.traded_on or row.processed_on or "", row.first_seen),
        ):
            rows, reason = activity_rows(movement=movement)
            export.activities.extend(rows)

            if reason is not None:
                export.skipped[reason] += 1

        exports.append(export)

    return Export(accounts=tuple(exports), unreadable=portfolio.unreadable)


def render(header: tuple[str, ...], rows: list[list[str]]) -> str:
    """
    A CSV file's text: a header and the rows, with Unix line endings.
    :param header: The column names
    :param rows: The rows
    :return: The text
    :rtype: str
    """

    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)

    return buffer.getvalue()


def write_private(path: Path, text: str) -> None:
    """
    Write a file only its owner can read, and never through a link.

    Created 0600 rather than written and then tightened, so there is no moment
    the account's positions sit world-readable under the umask. O_NOFOLLOW
    refuses a symlink planted at the name, which would otherwise be followed to
    overwrite whatever it points at.
    :param path: Where
    :param text: What
    :return: None
    """

    flags: int = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    descriptor: int = os.open(path, flags, OWNER_ONLY_FILE)

    with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as handle:
        handle.write(text)

    with contextlib.suppress(OSError):
        path.chmod(mode=OWNER_ONLY_FILE)


def write_export(export: Export, directory: Path) -> list[Path]:
    """
    Write every account's files into one owner-only directory.

    An account's activities file is written only when it has activities:
    an empty one imported into a Transactions-mode account would read as an
    account that never held anything.
    :param export: The export
    :param directory: Where
    :return: The files written
    :rtype: list[Path]
    """

    directory.mkdir(mode=OWNER_ONLY_DIR, parents=True, exist_ok=True)
    restrict_dir(path=directory)
    written: list[Path] = []

    for account in export.accounts:
        if account.holdings:
            path: Path = directory / f"{account.stem}.holdings.csv"
            write_private(path=path, text=render(HOLDINGS_COLUMNS, account.holdings))
            written.append(path)

        if account.activities:
            path = directory / f"{account.stem}.activities.csv"
            write_private(path=path, text=render(ACTIVITY_COLUMNS, account.activities))
            written.append(path)

    return written


def report(export: Export, directory: Path) -> list[str]:
    """
    What the export holds, one account at a time, and what it left out.

    Counts and reasons, never figures. The files carry the money; this is what
    a terminal or a cron mail shows, and a scheduled log is no place for a
    balance.
    :param export: The export
    :param directory: Where it was written
    :return: Lines to print
    :rtype: list[str]
    """

    lines: list[str] = [f"[*] Wealthfolio files in {directory}"]

    for account in export.accounts:
        lines.append(
            f"[+] {account.label}: {len(account.holdings)} holding rows, "
            f"{len(account.activities)} activities -> {account.stem}.*.csv"
        )
        lines.extend(f"    [!] {note}" for note in dict.fromkeys(account.notes))
        lines.extend(
            f"    [!] {count} movement{'s' if count != 1 else ''} left out: {reason}"
            for reason, count in sorted(account.skipped.items())
        )

    lines.extend(
        f"[-] {name} could not be read, so its accounts are missing: {reason}"
        for name, reason in export.unreadable
    )

    if not export.accounts and not export.unreadable:
        lines.append("[-] The workspace holds no accounts, so nothing was written.")

    return lines


def run(portfolio: Portfolio, directory: Path) -> tuple[list[str], bool]:
    """
    Build the export, write it, and say what it holds.

    Fails when a broker could not be read: the files are written regardless,
    because the accounts that could be read are still right, but a Wealthfolio
    total built from them is short by a whole broker, and a scheduled export
    that exited zero would hide that.
    :param portfolio: What the workspace holds
    :param directory: Where to write
    :return: (lines to print; whether the run should exit non-zero)
    :rtype: tuple[list[str], bool]
    """

    export: Export = build_export(portfolio=portfolio)

    try:
        write_export(export=export, directory=directory)

    except OSError as e:
        return [f"[-] Could not write to {directory}: {e.strerror or e}"], True

    return report(export=export, directory=directory), bool(export.unreadable)
