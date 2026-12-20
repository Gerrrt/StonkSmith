# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""
Money in, money out, and what is left: the cash-flow view.

Everything else StonkSmith records is what is *held*. This is what *moves*:
each month's income and spending as Monarch categorises it, the spending split
by Monarch's category groups, and Monarch's own net-worth readings, which count
the debts and the cash accounts the investment view leaves out.

**Three halves, kept apart.** ``monthly_income`` and the other readers turn a
Monarch answer into rows and nothing else, so every malformed shape can be
tested with plain dictionaries. ``save`` and ``load`` are the only code that
touches a database, and ``load`` opens it through a read-only SQLite URI.
``report`` and ``trailing`` work on what ``load`` returned.

**Where it is stored, and why there.** In the Monarch broker's own database,
in three tables of its own. That file is already owner-only, already in every
backup (``backup`` archives each ``*.db``), and already read by nothing that
would mistake these tables for accounts: ``read_workspace`` reads the account
tables by name. A separate JSON file would have needed all three properties
argued for again.

**What a month is.** A calendar month, keyed by its first day. The month the
read ran in is not over, so it is stored with ``complete = 0`` and left out of
every average: half a month's spending set beside a whole month's income reads
as a savings rate nobody has.

**What it never does.** Write to Monarch. The tools it reads through are
GetCashFlow and GetNetWorthHistory, under the same ``mcp:read`` grant the
account sync uses.
"""

import contextlib
import datetime as dt
import math
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import (
    Column,
    Engine,
    Float,
    Integer,
    MetaData,
    PrimaryKeyConstraint,
    String,
    Table,
    delete,
)
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from stonksmith.helpers.normalize import to_amount, to_iso_date

#: The database the tables live in, under the workspace directory.
DATABASE_NAME: str = "monarch.db"

#: Months read when the module is given no MONTHS option: a full year to
#: average, and the month in progress.
DEFAULT_MONTHS: int = 13

#: The most MONTHS accepts. Ten years is more than Monarch is likely to hold,
#: and a bound stops a typo asking for a century of pages.
MAX_MONTHS: int = 120

#: Full months the trailing summary averages over.
TRAILING_MONTHS: int = 12

#: Category groups named in the "where it went" line.
TOP_GROUPS: int = 5

#: Longest category-group name kept. Monarch's names are short; this only
#: stops one hostile string from filling a terminal.
NAME_LIMIT: int = 80

metadata = MetaData()

months_table = Table(
    "cash_flow_months",
    metadata,
    Column("month", String, primary_key=True),
    Column("income", Float, nullable=False),
    Column("spending", Float, nullable=False),
    Column("complete", Integer, nullable=False),
    Column("fetched_at", String, nullable=False),
)

groups_table = Table(
    "cash_flow_groups",
    metadata,
    Column("month", String, nullable=False),
    Column("category_group", String, nullable=False),
    Column("spending", Float, nullable=False),
    PrimaryKeyConstraint("month", "category_group"),
)

net_worth_table = Table(
    "net_worth_readings",
    metadata,
    Column("day", String, primary_key=True),
    Column("net_worth", Float, nullable=False),
    Column("assets", Float),
    Column("liabilities", Float),
)


@dataclass(frozen=True, slots=True)
class Month:
    """One calendar month's money in and out."""

    #: YYYY-MM-01
    month: str
    income: float
    #: Positive: what went out. A month of refunds can make it negative.
    spending: float
    complete: bool

    @property
    def saved(self) -> float:
        """Income less spending."""

        return self.income - self.spending

    @property
    def rate(self) -> float | None:
        """Saved as a share of income, or None when there was no income."""

        return self.saved / self.income if self.income > 0 else None


@dataclass(frozen=True, slots=True)
class Reading:
    """One of Monarch's dated net-worth readings."""

    day: str
    net_worth: float
    assets: float | None = None
    liabilities: float | None = None


@dataclass(frozen=True, slots=True)
class CashFlow:
    """Everything stored, oldest first."""

    months: tuple[Month, ...] = ()
    #: (month, category group) to spending.
    groups: dict[tuple[str, str], float] = field(default_factory=dict)
    readings: tuple[Reading, ...] = ()
    #: When the newest month was read, as stored.
    fetched_at: str = ""


@dataclass(frozen=True, slots=True)
class Summary:
    """The trailing full months, added up."""

    months: int
    first: str
    last: str
    income: float
    spending: float

    @property
    def saved(self) -> float:
        """Income less spending over the whole span."""

        return self.income - self.spending

    @property
    def rate(self) -> float | None:
        """Saved as a share of income, or None when there was none."""

        return self.saved / self.income if self.income > 0 else None

    @property
    def monthly_saved(self) -> float:
        """The average month's saving."""

        return self.saved / self.months

    @property
    def yearly_spending(self) -> float:
        """Spending scaled to twelve months."""

        return self.spending / self.months * 12


def window(today: dt.date, months: int) -> tuple[dt.date, dt.date]:
    """
    The first day of the oldest month to read, and today.
    :param today: The date the read runs on
    :param months: How many calendar months, counting the one in progress
    :return: (start, end), both inclusive
    :rtype: tuple[dt.date, dt.date]
    """

    index: int = today.year * 12 + today.month - 1 - (months - 1)

    return dt.date(index // 12, index % 12 + 1, 1), today


def _month_of(value: Any) -> str | None:
    """The YYYY-MM-01 a date Monarch gave falls in, or None."""

    day: str | None = to_iso_date(value)

    return f"{day[:7]}-01" if day else None


def _entries(payload: Any) -> list[dict[str, Any]]:
    """The dictionaries in a GetCashFlow answer's ``data``, and nothing else."""

    listed: Any = payload.get("data") if isinstance(payload, dict) else None

    if not isinstance(listed, list):
        return []

    return [entry for entry in listed if isinstance(entry, dict)]


def monthly_income(payload: Any) -> dict[str, float]:
    """
    Income per month, from GetCashFlow grouped by month and filtered to income.

    Two entries for one month are added rather than one replacing the other,
    and an entry with no readable month or amount is dropped, never read as 0.
    :param payload: Monarch's answer
    :return: Month to income
    :rtype: dict[str, float]
    """

    found: dict[str, float] = {}

    for entry in _entries(payload):
        month: str | None = _month_of(entry.get("month"))
        amount: float | None = to_amount(entry.get("amount"))

        if month is None or amount is None:
            continue

        found[month] = found.get(month, 0.0) + amount

    return found


def monthly_spending(payload: Any) -> dict[tuple[str, str], float]:
    """
    Spending per month and category group, from GetCashFlow grouped by month
    and category group and filtered to expenses.

    Monarch signs an expense negative; this stores what went out as positive.
    :param payload: Monarch's answer
    :return: (month, category group) to spending
    :rtype: dict[tuple[str, str], float]
    """

    found: dict[tuple[str, str], float] = {}

    for entry in _entries(payload):
        month: str | None = _month_of(entry.get("month"))
        amount: float | None = to_amount(entry.get("amount"))
        name: str = " ".join(str(object=entry.get("entity_name") or "").split())

        if month is None or amount is None:
            continue

        key = (month, (name or "Uncategorized")[:NAME_LIMIT])
        found[key] = found.get(key, 0.0) - amount

    return found


def net_worth_readings(payload: Any) -> list[Reading]:
    """
    Monarch's dated net-worth readings, from GetNetWorthHistory.
    :param payload: Monarch's answer
    :return: One reading per readable date, oldest first
    :rtype: list[Reading]
    """

    listed: Any = payload.get("snapshots") if isinstance(payload, dict) else None
    found: dict[str, Reading] = {}

    for entry in listed if isinstance(listed, list) else []:
        if not isinstance(entry, dict):
            continue

        day: str | None = to_iso_date(entry.get("date"))
        worth: float | None = to_amount(entry.get("net_worth"))

        if day is None or worth is None:
            continue

        found[day] = Reading(
            day=day,
            net_worth=worth,
            assets=to_amount(entry.get("assets_balance")),
            liabilities=to_amount(entry.get("liabilities_balance")),
        )

    return [found[day] for day in sorted(found)]


def build_months(
    income: dict[str, float],
    spending: dict[tuple[str, str], float],
    today: dt.date,
) -> list[Month]:
    """
    One Month for every month either answer mentions.

    A month Monarch reported spending for and no income has an income of 0,
    because Monarch was asked and had none. A month neither answer mentions is
    left out rather than written as a month of zeros.
    :param income: monthly_income()
    :param spending: monthly_spending()
    :param today: The date the read ran on
    :return: Oldest first
    :rtype: list[Month]
    """

    current: str = today.replace(day=1).isoformat()
    totals: dict[str, float] = {}

    for (month, _), amount in spending.items():
        totals[month] = totals.get(month, 0.0) + amount

    return [
        Month(
            month=month,
            income=income.get(month, 0.0),
            spending=totals.get(month, 0.0),
            complete=month < current,
        )
        for month in sorted(set(income) | set(totals))
    ]


def save(
    engine: Engine,
    months: Iterable[Month],
    groups: dict[tuple[str, str], float],
    readings: Iterable[Reading],
    fetched_at: str,
) -> int:
    """
    Store a read, replacing whatever an earlier read stored for its months.

    A month's category groups are deleted before they are written: a group
    re-categorised away since the last read would otherwise keep its old
    figure and be counted twice.
    :param engine: The Monarch database
    :param months: build_months()
    :param groups: monthly_spending()
    :param readings: net_worth_readings()
    :param fetched_at: When the read ran, UTC
    :return: The number of months stored
    :rtype: int
    """

    metadata.create_all(bind=engine)
    rows: list[Month] = list(months)

    with engine.begin() as conn:
        for month in rows:
            values: dict[str, Any] = {
                "income": month.income,
                "spending": month.spending,
                "complete": int(month.complete),
                "fetched_at": fetched_at,
            }
            conn.execute(
                sqlite_insert(months_table)
                .values(month=month.month, **values)
                .on_conflict_do_update(index_elements=["month"], set_=values)
            )
            conn.execute(
                delete(groups_table).where(groups_table.c.month == month.month)
            )

        for (month, name), amount in groups.items():
            conn.execute(
                groups_table.insert().values(
                    month=month, category_group=name, spending=amount
                )
            )

        for reading in readings:
            values = {
                "net_worth": reading.net_worth,
                "assets": reading.assets,
                "liabilities": reading.liabilities,
            }
            conn.execute(
                sqlite_insert(net_worth_table)
                .values(day=reading.day, **values)
                .on_conflict_do_update(index_elements=["day"], set_=values)
            )

    return len(rows)


def _finite(value: Any) -> float | None:
    """A stored number, or None for anything that is not a finite one."""

    if isinstance(value, bool) or not isinstance(value, int | float):
        return None

    return float(value) if math.isfinite(value) else None


def load(directory: Path) -> CashFlow | None:
    """
    What the workspace's Monarch database holds, read without writing.

    Through a read-only SQLite URI, so a reader cannot create the file, apply
    a migration or take a write lock.
    :param directory: The workspace directory
    :return: The stored cash flow, or None when nothing has been read yet
    :rtype: CashFlow | None
    """

    path: Path = directory / DATABASE_NAME

    if not path.is_file():
        return None

    with contextlib.closing(
        sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    ) as conn:
        names: set[str] = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }

        if months_table.name not in names:
            return None

        months: list[Month] = []
        fetched: str = ""

        for month, income, spending, complete, fetched_at in conn.execute(
            "SELECT month, income, spending, complete, fetched_at "
            "FROM cash_flow_months ORDER BY month"
        ):
            got_income, got_spending = _finite(income), _finite(spending)

            if got_income is None or got_spending is None:
                continue

            months.append(
                Month(
                    month=str(month),
                    income=got_income,
                    spending=got_spending,
                    complete=bool(complete),
                )
            )
            fetched = max(fetched, str(fetched_at or ""))

        groups: dict[tuple[str, str], float] = {}

        for month, name, amount in conn.execute(
            "SELECT month, category_group, spending FROM cash_flow_groups"
        ):
            if (value := _finite(amount)) is not None:
                groups[(str(month), str(name))] = value

        readings: list[Reading] = []

        if net_worth_table.name in names:
            for day, worth, assets, liabilities in conn.execute(
                "SELECT day, net_worth, assets, liabilities "
                "FROM net_worth_readings ORDER BY day"
            ):
                if (value := _finite(worth)) is not None:
                    readings.append(
                        Reading(
                            day=str(day),
                            net_worth=value,
                            assets=_finite(assets),
                            liabilities=_finite(liabilities),
                        )
                    )

    return CashFlow(
        months=tuple(months),
        groups=groups,
        readings=tuple(readings),
        fetched_at=fetched,
    )


def trailing(cashflow: CashFlow, count: int = TRAILING_MONTHS) -> Summary | None:
    """
    The newest ``count`` full months, added up.

    Only complete months, and only the newest run of them: a month the read
    did not cover is not filled in, so the span can be shorter than asked.
    :param cashflow: load()
    :param count: How many full months at most
    :return: The summary, or None when there is no full month
    :rtype: Summary | None
    """

    full: list[Month] = [month for month in cashflow.months if month.complete]
    chosen: list[Month] = full[-count:]

    if not chosen:
        return None

    return Summary(
        months=len(chosen),
        first=chosen[0].month,
        last=chosen[-1].month,
        income=sum(month.income for month in chosen),
        spending=sum(month.spending for month in chosen),
    )


def top_groups(
    cashflow: CashFlow, summary: Summary, limit: int = TOP_GROUPS
) -> list[tuple[str, float]]:
    """
    The category groups that took the most over the summary's months.
    :param cashflow: load()
    :param summary: trailing()
    :param limit: How many
    :return: (group, spending), largest first
    :rtype: list[tuple[str, float]]
    """

    totals: dict[str, float] = {}

    for (month, name), amount in cashflow.groups.items():
        if summary.first <= month <= summary.last:
            totals[name] = totals.get(name, 0.0) + amount

    ranked = sorted(totals.items(), key=lambda item: (-item[1], item[0]))

    return [item for item in ranked if item[1] > 0][:limit]


def month_end_worth(cashflow: CashFlow) -> dict[str, float]:
    """
    Each month's latest net-worth reading.
    :param cashflow: load()
    :return: YYYY-MM-01 to net worth
    :rtype: dict[str, float]
    """

    found: dict[str, float] = {}

    # Oldest first, so a later reading in the same month replaces an earlier.
    for reading in cashflow.readings:
        found[f"{reading.day[:7]}-01"] = reading.net_worth

    return found


def _money(value: float) -> str:
    """Dollars, signed, to the dollar: a cash-flow table is not a statement."""

    return f"-${-value:,.0f}" if value < 0 else f"${value:,.0f}"


def _rate(value: float | None) -> str:
    """A share as a percent, or a dash when there is none."""

    return "-" if value is None else f"{value * 100:.0f}%"


def report(cashflow: CashFlow | None) -> tuple[list[str], bool]:
    """
    The cash-flow view, as lines.
    :param cashflow: load()
    :return: (lines; whether the run should exit non-zero)
    :rtype: tuple[list[str], bool]
    """

    if cashflow is None or not cashflow.months:
        return [
            (
                "[-] No cash flow has been read from Monarch yet. Run "
                "`stonksmith monarch -M cashflow` once, then this again."
            )
        ], True

    worth: dict[str, float] = month_end_worth(cashflow=cashflow)
    read: str = cashflow.fetched_at[:10] or "at an unknown time"
    lines: list[str] = [
        f"[+] Cash flow from Monarch, read {read}",
        "",
        (
            f"    {'Month':<8} {'Income':>12} {'Spending':>12} {'Saved':>12} "
            f"{'Rate':>5} {'Net worth':>13}"
        ),
    ]

    for month in cashflow.months:
        label: str = month.month[:7] + ("" if month.complete else "*")
        held: float | None = worth.get(month.month)
        lines.append(
            f"    {label:<8} {_money(month.income):>12} {_money(month.spending):>12} "
            f"{_money(month.saved):>12} {_rate(month.rate):>5} "
            f"{_money(held) if held is not None else '-':>13}"
        )

    lines.append("")

    if not cashflow.months[-1].complete:
        lines.append("[*] * The month is not over; it is left out of every average.")

    summary: Summary | None = trailing(cashflow=cashflow)

    if summary is None:
        lines.append("[*] No full month yet, so there is no average to give.")
        return lines, False

    span: str = f"{summary.first[:7]} to {summary.last[:7]}"
    lines.append(
        f"[+] {summary.months} full month(s), {span}: income "
        f"{_money(summary.income)}, spending {_money(summary.spending)}, saved "
        f"{_money(summary.saved)} ({_rate(summary.rate)} of income), "
        f"{_money(summary.monthly_saved)} a month"
    )

    ranked: list[tuple[str, float]] = top_groups(cashflow=cashflow, summary=summary)

    if ranked and summary.spending > 0:
        shares: str = ", ".join(
            f"{name} {amount / summary.spending * 100:.0f}%" for name, amount in ranked
        )
        lines.append(f"[+] Where it went: {shares}")

    if len(cashflow.readings) >= 2:
        first, last = cashflow.readings[0], cashflow.readings[-1]
        lines.append(
            f"[+] Net worth: {_money(first.net_worth)} on {first.day} to "
            f"{_money(last.net_worth)} on {last.day}, "
            f"{_money(last.net_worth - first.net_worth)} (Monarch's figure, "
            "debts included)"
        )

    return lines, False
