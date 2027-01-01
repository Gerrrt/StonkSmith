# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""
One calendar year, and how much of what it added was yours to begin with.

``stonksmithdb review`` prints this. A balance that grew by ten thousand dollars
says nothing about investing until the deposits come out of it, and no broker
can take them out across every account. This does, and then asks what the same
money, put in on the same days, would have made in one index fund.

**Two ways to know what was deposited, and each account says which it used.**

- *log*: the broker records movements, so deposits and withdrawals are read off
  them, and everything else the balance did is growth.
- *units*: the broker records none (TSP, a hand-kept account, Monarch). Between
  two readings, the units already held times the change in price is growth, and
  whatever else the balance did was money arriving or leaving. A dividend that
  was reinvested without being recorded therefore reads as a deposit here,
  which is a known error and is printed with the figure.

An account with neither movements nor priced units is not split at all. Calling
its whole change growth would be a guess, and a flattering one.

**A year is only as long as its readings.** An account is measured from its
last reading before the year, or from its first one inside it, and the table
prints the date. Nothing is annualised or filled in.

Like ``etc.audit``, the module is a model and a printer: ``build_review`` takes
everything as arguments, and only ``run`` reads the config or the price feed.
"""

from __future__ import annotations

import datetime as dt
import itertools
import re
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING

from stonksmith.etc.portfolio import CARRY_DAYS, OBSERVED, account_label, as_date
from stonksmith.helpers.quotes import (
    QuotesUnavailable,
    close_on,
    daily_closes,
    dividend_events,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from stonksmith.etc.cashflow import CashFlow, Summary
    from stonksmith.etc.portfolio import (
        HoldingRow,
        NetWorthRow,
        Portfolio,
        TransactionRow,
    )

#: The one currency reviewed. Nothing here knows an exchange rate.
CURRENCY: str = "USD"

#: How an account's deposits were found.
LOG: str = "log"
UNITS: str = "units"
NEITHER: str = "-"

#: A change between two readings smaller than this, that price does not explain,
#: is rounding rather than a deposit: units are stored to six places and a
#: balance to the cent.
ROUNDING: float = 1.0

#: How old a unit count may be at the last reading before deposits are probably
#: missing from it. Most schedules are monthly, so a month and a half.
COUNT_DAYS: int = 45

#: How far a deposit's date in the log may sit from the reading that first shows
#: it, either way, since settling takes days. Units that move by more than the
#: slack outside that mean the log has a gap; below it is price and cash noise,
#: which a quiet account also has.
LOG_LAG: dt.timedelta = dt.timedelta(days=7)
LOG_SLACK: float = 50.0
LOG_SLACK_SHARE: float = 0.02

#: Words in a movement's type that take money out of the account. Read before
#: the words below, so "Contribution withdrawal" leaves rather than arrives.
LEAVES: tuple[str, ...] = ("WITHDRAW", "DISBURSEMENT")

#: A fund sold back. Against a named fund the proceeds stay as cash, like any
#: sale. With no fund named, as a 529 plan's page lists it, the money left.
REDEEMED: tuple[str, ...] = ("REDEMPTION", "REDEEM")

#: Words that bring money in.
ARRIVES: tuple[str, ...] = ("CONTRIBUTION", "DEPOSIT", "GIFT")

#: A movement whose sign says which way it went.
EITHER_WAY: str = "TRANSFER"

#: Income, by the words that name it. Capital gains a fund distributes are
#: income received, like a dividend, and not a gain on a sale.
DIVIDENDS: tuple[str, ...] = ("DIVIDEND", "DISTRIBUTION")
CAPITAL_GAINS: tuple[str, ...] = ("CAPITAL_GAIN", "CAPITAL GAIN")
INTEREST: tuple[str, ...] = ("INTEREST",)
CHARGES: tuple[str, ...] = ("FEE", "TAX")

#: Movements inside an account: money becoming units, or the reverse.
INTERNAL: tuple[str, ...] = (
    "BUY",
    "SELL",
    "SOLD",
    "PURCHASE",
    "REI",
    "SPLIT",
    *REDEEMED,
)

#: How near a unit count must be to a whole multiple to be a stock split, how
#: near the price must be to moving the other way by as much, and how far a
#: price must move before units that do not divide evenly leave it in doubt.
SPLIT_UNITS: float = 0.01
SPLIT_PRICE: float = 0.15
SPLIT_DOUBT: float = 0.6

#: The public chart endpoint the manual broker and ``dividends`` already use,
#: asked for a span of dates. It is sent a ticker and two dates, never a figure.
BENCHMARK_URL: str = (
    "https://query1.finance.yahoo.com/v8/finance/chart/"
    "{symbol}?interval=1d&period1={start}&period2={end}&events=div"
)
USER_AGENT: str = (
    "Mozilla/5.0 (compatible; stonksmith; +https://github.com/Gerrrt/StonkSmith)"
)

#: Days of prices asked for before the first one needed, so a span that opens
#: on a holiday still has a close to start from.
LEAD_DAYS: int = 10

#: How old a close may be and still price a day. Markets have not shut for
#: longer than a long weekend in decades; past this the feed has a hole.
QUOTE_DAYS: int = 7

#: The identity of one account: broker, account key.
type AccountKey = tuple[str, str]


@dataclass(frozen=True, slots=True)
class Flow:
    """Money that crossed an account's edge: in is positive."""

    day: dt.date
    amount: float


@dataclass(frozen=True, slots=True)
class AccountYear:
    """One account between its first and last reading of the year."""

    label: str
    opened: dt.date
    closed: dt.date
    opening: float
    closing: float
    flows: tuple[Flow, ...] = ()
    method: str = NEITHER
    #: The date the newest unit count was true, where the source dates it.
    counted: dt.date | None = None
    #: The log's first entry, where it is later than the first reading and no
    #: unit counts exist to show whether anything came before it.
    unchecked: dt.date | None = None

    @property
    def stale_count(self) -> bool:
        """Whether deposits inferred from units stop well short of the year."""

        return (
            self.method == UNITS
            and self.counted is not None
            and (self.closed - self.counted).days > COUNT_DAYS
        )

    @property
    def added(self) -> float:
        """Net money in."""

        return sum((flow.amount for flow in self.flows), 0.0)

    @property
    def growth(self) -> float:
        """What the balance did that the deposits do not explain."""

        return self.closing - self.opening - self.added


@dataclass(frozen=True, slots=True)
class Income:
    """What the movement logs say was received and charged."""

    dividends: float = 0.0
    capital_gains: float = 0.0
    interest: float = 0.0
    charges: float = 0.0
    #: The earliest movement on record in the year, or None when there is none.
    since: dt.date | None = None
    #: Movement types nothing here knows, with the money they carried.
    unknown: tuple[tuple[str, float], ...] = ()


@dataclass(frozen=True, slots=True)
class Fees:
    """What the funds charged, estimated from stated ratios."""

    amount: float = 0.0
    #: Symbols held with no stated ratio, so not in the amount.
    unpriced: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Benchmark:
    """An index fund's published closes and dividends over the year."""

    symbol: str
    prices: dict[dt.date, float]
    dividends: dict[dt.date, float]

    def growth_of(self, amount: float, start: dt.date, end: dt.date) -> float | None:
        """
        What an amount would have gained in the fund, dividends reinvested.
        :param amount: The money put in
        :param start: The day it went in
        :param end: The day it is valued
        :return: The gain, or None when the fund has no close near either day
        :rtype: float | None
        """

        bought = close_on(prices=self.prices, day=start)
        valued = close_on(prices=self.prices, day=end)

        if bought is None or valued is None:
            return None

        if max((start - bought[0]).days, (end - valued[0]).days) > QUOTE_DAYS:
            return None

        units: float = 1.0

        for day, paid in self.dividends.items():
            # After the day bought: on the ex-date itself the close no longer
            # carries the dividend, and a buyer that day is not paid it.
            price = close_on(prices=self.prices, day=day)

            if bought[0] < day <= valued[0] and price is not None:
                units *= 1 + paid / price[1]

        return amount * (units * valued[1] / bought[1] - 1)


@dataclass(frozen=True, slots=True)
class Review:
    """Everything one year's readings support."""

    year: int
    accounts: tuple[AccountYear, ...] = ()
    income: Income = Income()
    fees: Fees = Fees()
    saving: Summary | None = None
    unreadable: tuple[tuple[str, str], ...] = ()
    #: Accounts left out for being in another currency.
    foreign: tuple[str, ...] = ()
    #: Accounts whose income no log records.
    unlogged: int = 0

    @property
    def split(self) -> tuple[AccountYear, ...]:
        """The accounts whose change could be told apart."""

        return tuple(one for one in self.accounts if one.method != NEITHER)

    @property
    def growth(self) -> float:
        """Growth across the accounts that could be split."""

        return sum((one.growth for one in self.split), 0.0)

    @property
    def rate(self) -> float | None:
        """
        Growth over the average money at work: the Modified Dietz return.

        Each sum counts for the share of the span it was invested, so a deposit
        made in December does not dilute eleven months it was not there for.
        :return: The rate over the span, not annualised, or None
        :rtype: float | None
        """

        if not self.split:
            return None

        start: dt.date = min(one.opened for one in self.split)
        end: dt.date = max(one.closed for one in self.split)
        span: int = (end - start).days

        if span <= 0:
            return None

        at_work: float = sum(
            (
                one.opening * (one.closed - one.opened).days
                + sum(f.amount * (one.closed - f.day).days for f in one.flows)
            )
            / span
            for one in self.split
        )

        return self.growth / at_work if at_work > 0 else None


def default_year(today: dt.date) -> int:
    """
    The year a bare ``review`` means: last year in January, this one after.
    :param today: The day it runs
    :return: The year
    :rtype: int
    """

    return today.year - 1 if today.month == 1 else today.year


def _has(tx_type: str | None, words: tuple[str, ...]) -> bool:
    """
    Whether a word of a movement's type starts with any of these.

    Starts, not contains: "FOREIGN" has "REI" inside it.
    :param tx_type: The source's type
    :param words: Upper-case words
    :return: Whether one matches
    :rtype: bool
    """

    upper: str = (tx_type or "").upper()

    return any(re.search(rf"(?<![A-Z]){word}", upper) for word in words)


def _leaves(row: TransactionRow) -> bool:
    """Whether a movement's type says money left the account."""

    return _has(row.tx_type, LEAVES) or (not row.symbol and _has(row.tx_type, REDEEMED))


def _crosses(row: TransactionRow) -> bool:
    """Whether a movement's type names money going in or out of the account."""

    # A "Contribution Fee" is a charge, which is growth lost and not money added.
    return not _has(row.tx_type, CHARGES) and (
        _leaves(row) or _has(row.tx_type, (*ARRIVES, EITHER_WAY))
    )


def _unvalued(row: TransactionRow) -> bool:
    """Whether a movement crossed the account's edge at an unstated amount."""

    return (
        _crosses(row) and not crossing(row) and (row.value is None or bool(row.units))
    )


def _when(row: TransactionRow) -> dt.date | None:
    """When a movement settled, or traded where that is missing."""

    return as_date(row.processed_on) or as_date(row.traded_on)


def _alike(row: TransactionRow) -> tuple[object, ...]:
    """Everything about a movement but the source's id and when it was seen."""

    return (
        row.broker,
        row.account_key,
        (row.tx_type or "").upper(),
        row.symbol,
        row.description,
        row.units,
        row.price,
        row.value,
        row.currency,
        row.processed_on,
        row.traded_on,
    )


def distinct(rows: Iterable[TransactionRow]) -> list[TransactionRow]:
    """
    Each movement once, where a source has re-sent its history under new ids.

    The database keys a movement on the source's own id. When an aggregator
    rebuilds a connection it issues new ids for the same movements, every one
    is stored a second time, and a sum over the log doubles.

    Two alike are not proof of that: a second deposit of the same size can post
    a run later than the first. A re-send repeats a stretch of history, so a run
    is one only when it repeats movements from two days or more, in any of the
    broker's accounts. Twins inside one run are always two movements.
    :param rows: Movements as stored
    :return: The movements, the first seen first
    :rtype: list[TransactionRow]
    """

    # The log reads newest first, and a copy can only be told from its original
    # once the original has been met.
    stored: list[TransactionRow] = sorted(rows, key=lambda row: row.first_seen)
    earliest: dict[tuple[object, ...], str] = {}

    for row in stored:
        same = _alike(row)
        earliest[same] = min(row.first_seen, earliest.get(same, row.first_seen))

    repeated: dict[tuple[str, str], set[dt.date | None]] = {}

    for row in stored:
        if row.first_seen > earliest[_alike(row)]:
            run = (row.broker, row.first_seen[:10])
            repeated.setdefault(run, set()).add(_when(row))

    kept: list[TransactionRow] = []
    seen: Counter[tuple[object, ...]] = Counter()
    in_run: Counter[tuple[object, ...]] = Counter()

    for row in stored:
        same = _alike(row)
        in_run[(*same, row.first_seen)] += 1
        resent: bool = len(repeated.get((row.broker, row.first_seen[:10]), ())) > 1

        if not resent or in_run[(*same, row.first_seen)] > seen[same]:
            seen[same] += 1
            kept.append(row)

    return kept


def crossing(row: TransactionRow) -> float | None:
    """
    The money a movement brought into the account, or took out.
    :param row: The movement
    :return: Signed dollars, or None when it stayed inside the account
    :rtype: float | None
    """

    # A transfer of shares can arrive with no dollar amount, only the units.
    amount: float = row.value or (row.units or 0.0) * (row.price or 0.0)

    if _has(row.tx_type, CHARGES):
        return None

    if _leaves(row):
        return -abs(amount)

    if _has(row.tx_type, ARRIVES):
        return abs(amount)

    if _has(row.tx_type, (EITHER_WAY,)):
        return amount

    # An IRA's "distribution" is money leaving. A fund's is income arriving,
    # and one reinvested is the purchase it paid for.
    if (
        _has(row.tx_type, ("DISTRIBUTION",))
        and not _has(row.tx_type, ("REINVEST",))
        and amount < 0
    ):
        return amount

    return None


def _readings(
    rows: Iterable[NetWorthRow], year: int, today: dt.date
) -> dict[AccountKey, list[NetWorthRow]]:
    """
    Each account's readings that bear on the year, oldest first.

    The year ends with the last reading dated on or before the next 1 January.
    Markets are closed that day, so a balance read then is still the year-end
    close, and it is the first one to hold what was paid in on 31 December.
    :param rows: The account series
    :param year: The year
    :param today: The day it runs
    :return: Account to its opening reading and every later one
    :rtype: dict[AccountKey, list[NetWorthRow]]
    """

    start: str = dt.date(year, 1, 1).isoformat()
    oldest: str = (dt.date(year, 1, 1) - dt.timedelta(days=CARRY_DAYS)).isoformat()
    end: str = min(dt.date(year + 1, 1, 1), today).isoformat()
    found: dict[AccountKey, list[NetWorthRow]] = {}

    for row in rows:
        if row.basis == OBSERVED and oldest <= row.date <= end:
            found.setdefault((row.broker, row.account_key), []).append(row)

    kept: dict[AccountKey, list[NetWorthRow]] = {}

    for key, readings in found.items():
        # An account read only either side of the year was not read in it.
        if not any(row.date[:4] == str(year) for row in readings):
            continue

        readings.sort(key=lambda row: row.date)
        before: list[NetWorthRow] = [row for row in readings if row.date <= start]
        after: list[NetWorthRow] = [row for row in readings if row.date > start]
        kept[key] = before[-1:] + after

    return kept


def _positions(
    rows: Iterable[HoldingRow],
) -> dict[tuple[str, str, str], dict[str, tuple[float, float]]]:
    """
    Units and price per symbol, for every reading that lists priced units.

    Two rows of one symbol are one position: TSP writes its estimated units
    apart from its stated ones. A reading with a position that cannot be priced
    is left out whole, because its price change would be read as a deposit, and
    so is one with a position priced in another currency.
    :param rows: Every position from every snapshot
    :return: (broker, account key, run) to symbol to (units, price)
    :rtype: dict[tuple[str, str, str], dict[str, tuple[float, float]]]
    """

    found: dict[tuple[str, str, str], dict[str, tuple[float, float]]] = {}
    broken: set[tuple[str, str, str]] = set()

    for row in rows:
        run: tuple[str, str, str] = (row.broker, row.account_key, row.scraped_at)

        if not row.units:
            # Worth something with no count: its gain would read as a deposit.
            if row.value or (row.units is None and row.value is None):
                broken.add(run)

            # Counted, and none: a reading of nothing held, not a missing one.
            elif row.units is not None:
                found.setdefault(run, {})

            continue

        price: float | None = row.price or (
            row.value / row.units if row.value is not None else None
        )

        if price is None or row.currency != CURRENCY:
            broken.add(run)
            continue

        symbol: str = row.symbol or row.name or ""
        held: float = found.setdefault(run, {}).get(symbol, (0.0, 0.0))[0]
        found[run][symbol] = (held + row.units, price)

    return {run: held for run, held in found.items() if run not in broken}


def _split_ratio(before: tuple[float, float], now: tuple[float, float]) -> float | None:
    """
    How many units each old one became, where a stock split explains both moves.
    :param before: Units and price at the earlier reading
    :param now: Units and price at the later one
    :return: The ratio, 1.0 for no split, or None when it looks like one and the
        units do not say which
    :rtype: float | None
    """

    if not before[1] or not now[1] or before[0] <= 0 or now[0] <= 0:
        return 1.0

    units: float = now[0] / before[0]
    price: float = now[1] / before[1]

    if abs(units * price - 1) > SPLIT_PRICE:
        return 1.0

    # Two for one, three for two, or the same the other way round.
    larger: float = max(units, 1 / units)
    whole: float = 1.5 if larger < 1.75 else float(round(larger))

    if abs(larger / whole - 1) <= SPLIT_UNITS:
        return whole if units > 1 else 1 / whole

    return None if min(price, 1 / price) <= SPLIT_DOUBT else 1.0


def unit_flows(
    readings: list[NetWorthRow],
    positions: dict[tuple[str, str, str], dict[str, tuple[float, float]]],
    whole: bool = True,
) -> tuple[Flow, ...] | None:
    """
    Deposits inferred from what price does not explain.
    :param readings: One account's readings, oldest first
    :param positions: _positions()
    :param whole: Whether the first and last readings must both list units. A
        change outside the listed stretch goes unexplained, which a split of
        the year cannot allow and a check on a log can
    :return: The flows, or None when too few readings list their units, or a
        split cannot be told from a purchase
    :rtype: tuple[Flow, ...] | None
    """

    listed: list[tuple[NetWorthRow, dict[str, tuple[float, float]]]] = [
        (row, positions[run])
        for row in readings
        if (run := (row.broker, row.account_key, row.scraped_at)) in positions
    ]

    if len(listed) < 2:
        return None

    if whole and not (listed[0][0] is readings[0] and listed[-1][0] is readings[-1]):
        return None

    flows: list[Flow] = []

    for (before, held), (after, now) in itertools.pairwise(listed):
        # A symbol gone by the later reading has no later price. It is taken as
        # sold at its last one, so the sale itself is neither gain nor deposit.
        moved: float = 0.0

        for symbol in held.keys() & now.keys():
            units, price = held[symbol]
            ratio = _split_ratio(before=held[symbol], now=now[symbol])

            if ratio is None:
                return None

            moved += units * (ratio * now[symbol][1] - price)

        rest: float = (after.value or 0.0) - (before.value or 0.0) - moved
        day: dt.date | None = as_date(after.date)

        if abs(rest) >= ROUNDING and day is not None:
            flows.append(Flow(day=day, amount=rest))

    return tuple(flows)


def _log_flows(
    log: list[TransactionRow],
    inferred: tuple[Flow, ...] | None,
    first: NetWorthRow,
    last: NetWorthRow,
) -> tuple[Flow, ...] | None:
    """
    Deposits the log records, where it can be trusted to hold them all.

    Balances go on being stored when a broker stops sharing movements, and can
    predate the first it shared, so having a log is not proof it covers the
    span. Units that move well before its first entry, or after its last, are
    deposits or withdrawals it missed.
    :param log: One account's movements, each once
    :param inferred: unit_flows() over whatever readings list units, or None
    :param first: The opening reading
    :param last: The closing reading
    :return: The flows, or None when the log cannot say
    :rtype: tuple[Flow, ...] | None
    """

    start, end = as_date(first.date), as_date(last.date)
    dated: list[tuple[dt.date, TransactionRow]] = [
        (day, row) for row in log if (day := _when(row)) is not None
    ]

    if not dated or start is None or end is None:
        return None

    inside = [(day, row) for day, row in dated if start < day <= end]

    # Nothing here knows an exchange rate, so money that came in another
    # currency is as good as unstated.
    if any(
        _unvalued(row) or (row.currency != CURRENCY and crossing(row))
        for _, row in inside
    ):
        return None

    # Up to the closing reading: what was logged since says nothing of the span.
    quiet: dt.date = max((d for d, _ in dated if d <= end), default=start) + LOG_LAG
    began: dt.date = min(day for day, _ in dated) - LOG_LAG
    # The furthest the total strays, not where it ends: a deposit and a later
    # withdrawal both missed end at zero. Nor every size added up, since prices
    # a day apart stray by a few dollars and come back, over and over.
    strays = itertools.accumulate(
        f.amount for f in inferred or () if f.day < began or f.day > quiet
    )
    missed: float = max(map(abs, strays), default=0.0)

    if missed > max(LOG_SLACK, LOG_SLACK_SHARE * (last.value or 0.0)):
        return None

    return tuple(
        Flow(day=day, amount=amount) for day, row in inside if (amount := crossing(row))
    )


def _account_year(
    readings: list[NetWorthRow],
    log: list[TransactionRow],
    positions: dict[tuple[str, str, str], dict[str, tuple[float, float]]],
    counted: dt.date | None,
) -> AccountYear | None:
    """
    One account's year, by whichever method its broker supports.
    :param readings: Its readings, oldest first
    :param log: Its movements, each once
    :param positions: _positions()
    :param counted: When its newest unit count was true, where that is stated
    :return: The account, or None when its readings are undated
    :rtype: AccountYear | None
    """

    first, last = readings[0], readings[-1]
    opened, closed = as_date(first.date), as_date(last.date)

    if opened is None or closed is None:
        return None

    inferred = unit_flows(readings=readings, positions=positions)
    partial = unit_flows(readings=readings, positions=positions, whole=False)
    flows = _log_flows(log=log, inferred=partial, first=first, last=last)
    method: str = LOG if flows is not None else UNITS
    began: dt.date | None = min(filter(None, map(_when, log)), default=None)
    late: bool = flows is not None and partial is None and began is not None
    flows = inferred if flows is None else flows

    return AccountYear(
        # The newest name: a renamed account goes by what it is called now.
        label=account_label(last),
        opened=opened,
        closed=closed,
        opening=first.value or 0.0,
        closing=last.value or 0.0,
        flows=flows or (),
        method=NEITHER if flows is None else method,
        counted=counted,
        unchecked=began if late and began and began > opened else None,
    )


def _income(
    rows: Iterable[TransactionRow],
    year: int,
    measured: dict[AccountKey, tuple[dt.date, dt.date]],
) -> Income:
    """
    What the logs say the year paid and charged.

    The whole year's record, which can reach back before an account's first
    reading. An unknown movement is reported only inside the days its account
    was measured over, because outside them it cannot have moved the growth.
    :param rows: Movements, each once
    :param year: The year
    :param measured: Account to the days it was measured between
    :return: The totals, and when the record begins
    :rtype: Income
    """

    totals: dict[str, float] = {}
    unknown: dict[str, float] = {}
    days: list[dt.date] = []

    for row in rows:
        day: dt.date | None = _when(row)

        if day is None or day.year != year:
            continue

        days.append(day)
        amount: float = row.value or 0.0

        if crossing(row) is not None:
            continue

        # In order: "Capital gain distribution" is a gain before it is a
        # dividend, and a tax named on a dividend stays with the dividend.
        for name, words in (
            # A reinvestment is the purchase the payout paid for, recorded as
            # a second movement with the opposite sign. Counting both is zero.
            ("internal", ("REINVEST",) if amount < 0 else ()),
            ("gains", CAPITAL_GAINS),
            ("dividends", DIVIDENDS),
            ("interest", INTEREST),
            ("internal", INTERNAL),
            ("charges", CHARGES),
        ):
            if _has(row.tx_type, words):
                totals[name] = totals.get(name, 0.0) + amount
                break

        else:
            opened, closed = measured.get(
                (row.broker, row.account_key), (dt.date.max, dt.date.min)
            )

            if amount and opened < day <= closed:
                kind: str = row.tx_type or "(no type)"
                unknown[kind] = unknown.get(kind, 0.0) + amount

    return Income(
        dividends=totals.get("dividends", 0.0),
        capital_gains=totals.get("gains", 0.0),
        interest=totals.get("interest", 0.0),
        charges=totals.get("charges", 0.0),
        since=min(days, default=None),
        unknown=tuple(sorted(unknown.items())),
    )


def _fees(
    readings: Iterable[list[NetWorthRow]],
    positions: dict[tuple[str, str, str], dict[str, tuple[float, float]]],
    ratios: dict[str, float],
) -> Fees:
    """
    Each fund's stated ratio on what was held, for the days it was held.
    :param readings: Each account's readings, oldest first
    :param positions: _positions()
    :param ratios: Symbol to expense ratio, in percent
    :return: The estimate
    :rtype: Fees
    """

    amount: float = 0.0
    unpriced: set[str] = set()

    for account in readings:
        held: dict[str, tuple[float, float]] = {}

        for index, row in enumerate(account):
            # A reading that lists no units still holds what the last one did.
            held = positions.get((row.broker, row.account_key, row.scraped_at), held)
            later: NetWorthRow | None = (
                account[index + 1] if index + 1 < len(account) else None
            )
            start = as_date(row.date)
            end = as_date(later.date) if later else None

            if start is None or end is None:
                continue

            for symbol, (units, price) in held.items():
                if symbol not in ratios:
                    unpriced.add(symbol)
                    continue

                years: float = (end - start).days / 365
                amount += units * price * ratios[symbol] / 100 * years

    return Fees(amount=amount, unpriced=tuple(sorted(unpriced)))


def _saving(cashflow: CashFlow | None, year: int) -> Summary | None:
    """
    The year's full months of cash flow, added up.
    :param cashflow: What Monarch reported, or None
    :param year: The year
    :return: The summary, or None when no full month is stored
    :rtype: Summary | None
    """

    from stonksmith.etc.cashflow import CashFlow, trailing

    if cashflow is None:
        return None

    return trailing(
        cashflow=CashFlow(
            months=tuple(
                month for month in cashflow.months if month.month[:4] == str(year)
            )
        )
    )


def build_review(
    portfolio: Portfolio,
    year: int,
    today: dt.date,
    ratios: dict[str, float] | None = None,
    cashflow: CashFlow | None = None,
) -> Review:
    """
    Put one year together from what the workspace holds.
    :param portfolio: The workspace, read with its holdings history
    :param year: The year
    :param today: The day it runs
    :param ratios: Symbol to expense ratio, in percent
    :param cashflow: What Monarch reported, or None
    :return: The review
    :rtype: Review
    """

    movements: list[TransactionRow] = distinct(portfolio.transactions)
    positions = _positions(portfolio.holdings_history)
    readings = _readings(
        rows=(row for row in portfolio.net_worth if row.currency == CURRENCY),
        year=year,
        today=today,
    )
    logs: dict[AccountKey, list[TransactionRow]] = {}

    for row in movements:
        logs.setdefault((row.broker, row.account_key), []).append(row)

    # From the history rather than today's holdings: a past year is judged on
    # the count it had then.
    counted: dict[tuple[str, str, str], dt.date] = {}

    for row in portfolio.holdings_history:
        if (day := as_date(row.units_as_of)) is not None:
            run_key = (row.broker, row.account_key, row.scraped_at)
            counted[run_key] = max(day, counted.get(run_key, day))

    accounts: dict[AccountKey, AccountYear] = {
        key: one
        for key, rows in readings.items()
        if (
            one := _account_year(
                readings=rows,
                log=logs.get(key, []),
                positions=positions,
                counted=counted.get((*key, rows[-1].scraped_at)),
            )
        )
        is not None
    }

    return Review(
        year=year,
        accounts=tuple(sorted(accounts.values(), key=lambda one: -one.closing)),
        income=_income(
            rows=(row for row in movements if row.currency == CURRENCY),
            year=year,
            measured={key: (one.opened, one.closed) for key, one in accounts.items()},
        ),
        fees=_fees(readings.values(), positions, ratios or {}),
        saving=_saving(cashflow=cashflow, year=year),
        unreadable=portfolio.unreadable,
        foreign=tuple(
            sorted(
                {
                    account_label(row)
                    for row in portfolio.net_worth
                    if row.currency != CURRENCY and row.date[:4] == str(year)
                }
            )
        ),
        unlogged=sum(1 for key in readings if key not in logs),
    )


def in_the_index(review: Review, benchmark: Benchmark) -> tuple[float, float] | None:
    """
    What the same money, on the same days, would have gained in one fund.

    Opening balances go in on the day each account was first read, and every
    deposit on its own day, so the comparison differs only in what was held.

    A reading is dated when it was taken, and taken before the day's prices are
    out it holds the close before. Nothing stored says which, and one account's
    first reading says nothing of its last or of another account's, so each is
    priced every way and the extremes are added up. Deposits are dated by the
    broker and do not move. An account read on one day only has no time to
    compare and is left out.
    :param review: The year
    :param benchmark: The fund
    :return: The least and most it could have gained, or None when the fund's
        prices do not cover the days
    :rtype: tuple[float, float] | None
    """

    least: float = 0.0
    most: float = 0.0

    for one in review.split:
        if one.opened == one.closed:
            continue

        gains: list[float] = []

        for early, late in itertools.product((0, 1), repeat=2):
            opened: dt.date = one.opened - dt.timedelta(days=early)
            closed: dt.date = one.closed - dt.timedelta(days=late)
            parts: list[float | None] = [
                # Money added on the last day has had no time to grow.
                benchmark.growth_of(flow.amount, flow.day, max(closed, flow.day))
                for flow in (Flow(day=opened, amount=one.opening), *one.flows)
            ]

            if None in parts:
                return None

            gains.append(sum(part for part in parts if part is not None))

        least += min(gains)
        most += max(gains)

    return least, most


def fetch_benchmark(symbol: str, start: dt.date, end: dt.date) -> Benchmark:
    """
    One fund's closes and dividends over a span, from the public chart feed.
    :param symbol: The fund's ticker
    :param start: The first day needed
    :param end: The last day needed
    :return: The fund
    :rtype: Benchmark
    :raises QuotesUnavailable: when the feed does not answer with one
    """

    import requests

    def stamp(day: dt.date) -> int:
        return int(dt.datetime.combine(day, dt.time(), tzinfo=dt.UTC).timestamp())

    try:
        response = requests.get(
            BENCHMARK_URL.format(
                symbol=symbol,
                start=stamp(start - dt.timedelta(days=LEAD_DAYS)),
                end=stamp(end + dt.timedelta(days=1)),
            ),
            headers={"User-Agent": USER_AGENT},
            timeout=20,
        )

    except requests.RequestException as e:
        raise QuotesUnavailable(
            f"the price feed could not be reached ({type(e).__name__})"
        ) from e

    return Benchmark(
        symbol=symbol,
        prices=daily_closes(payload=response.text),
        dividends=dividend_events(payload=response.text),
    )


def _money(amount: float) -> str:
    """Whole dollars, signed: a year is not read to the cent."""

    rounded: int = round(amount)

    return f"-${-rounded:,}" if rounded < 0 else f"${rounded:,}"


def _headline(review: Review) -> list[str]:
    """
    Opening to closing, and how much of it was deposits.
    :param review: The year
    :return: Lines to print
    :rtype: list[str]
    """

    split = review.split
    start: dt.date = min(one.opened for one in review.accounts)
    end: dt.date = max(one.closed for one in review.accounts)
    lines: list[str] = [f"[+] {review.year} in review: {start} to {end}"]

    # A week of slack: a year read from 3 January is a whole one.
    if start > dt.date(review.year, 1, 8):
        lines.append(
            f"[!] Nothing was read before {start}, so this is not the whole year. "
            "Every figure below covers only the days it names."
        )

    if not split:
        return lines

    change: float = sum(one.closing - one.opening for one in split)
    put_in: float = sum(one.added for one in split)
    lines += [
        "",
        f"    {'First readings':<22}{_money(sum(o.opening for o in split)):>14}",
        f"    {'Money added, net':<22}{_money(put_in):>14}",
        f"    {'Investment growth':<22}{_money(review.growth):>14}",
        f"    {'Last readings':<22}{_money(sum(o.closing for o in split)):>14}",
        "",
    ]

    # Shares only when both added something: "140% from deposits, -40% from
    # growth" is arithmetic, not an answer.
    if put_in > 0 and review.growth > 0:
        lines.append(
            f"[+] Of the {_money(change)} increase, {put_in / change:.0%} was money "
            f"you added and {review.growth / change:.0%} was growth."
        )

    if (rate := review.rate) is not None:
        lines.append(
            f"[+] Return on the money at work: {rate:+.1%} over the span, "
            "not annualised."
        )

    return lines


def _benchmark_lines(
    review: Review, benchmark: Benchmark | None, problem: str
) -> list[str]:
    """
    The same money in an index fund, or why that is not here.
    :param review: The year
    :param benchmark: The fund, or None
    :param problem: Why there is no fund, or "" when none was asked for
    :return: Lines to print
    :rtype: list[str]
    """

    if all(one.opened == one.closed for one in review.split):
        return []

    if benchmark is None:
        return [f"[-] No index comparison: {problem}"] if problem else []

    gains: tuple[float, float] | None = in_the_index(review, benchmark)

    if gains is None:
        return [
            (
                f"[-] No index comparison: {benchmark.symbol} has no price within "
                f"{QUOTE_DAYS} days of a day that needs one."
            )
        ]

    low, high = (_money(gain) for gain in gains)
    worst, best = (_gap(review.growth - gain) for gain in reversed(gains))
    same: str = (
        f"[+] The same money on the same days in {benchmark.symbol}, dividends "
        "reinvested, would have grown "
    )

    if low == high:
        return [f"{same}{low}: you were {best}."]

    return [
        f"{same}between {low} and {high}: you were between {worst} and {best}.",
        (
            "[*] A range, because a balance read before that day's prices are out "
            "holds the day before's, and nothing stored says which."
        ),
    ]


def _gap(amount: float) -> str:
    """A lead or a shortfall, in words."""

    return f"{_money(abs(amount))} {'ahead' if amount >= 0 else 'behind'}"


def _account_lines(review: Review) -> list[str]:
    """
    One row per account, and what the methods cannot see.
    :param review: The year
    :return: Lines to print
    :rtype: list[str]
    """

    width: int = max(len("Account"), *(len(one.label) for one in review.accounts))
    lines: list[str] = [
        "",
        (
            f"    {'Account':<{width}}  {'From':<10}  {'To':<10} {'First':>11} "
            f"{'Added':>11} {'Growth':>11} {'Last':>11}  By"
        ),
    ]

    for one in review.accounts:
        known: bool = one.method != NEITHER
        lines.append(
            f"    {one.label:<{width}}  {one.opened}  {one.closed} "
            f"{_money(one.opening):>11} {_money(one.added) if known else '-':>11} "
            f"{_money(one.growth) if known else '-':>11} "
            f"{_money(one.closing):>11}  {one.method}"
        )

    lines.append("")

    if any(one.method == UNITS for one in review.accounts):
        lines.append(
            "[*] By units: no complete movement log, so money added comes from unit "
            "counts. A reinvested dividend counts as added there, not as growth."
        )

    lines.extend(
        f"[!] {one.label}: its unit count is from {one.counted}, so anything paid "
        "in since is in neither Added nor Last."
        for one in review.accounts
        if one.stale_count
    )

    lines.extend(
        f"[!] {one.label}: its movement log begins {one.unchecked}, so anything "
        "paid in before then is counted as growth."
        for one in review.accounts
        if one.unchecked
    )

    if missing := len(review.accounts) - len(review.split):
        lines.append(
            f"[-] {missing} account(s) have no complete log in dollars and no "
            "unit counts that settle it, so their change is in none of the totals "
            "above."
        )

    return lines


def _income_lines(review: Review) -> list[str]:
    """
    Dividends, interest, fund fees and the savings rate.
    :param review: The year
    :return: Lines to print
    :rtype: list[str]
    """

    income, fees, saving = review.income, review.fees, review.saving
    lines: list[str] = []

    if income.since is None:
        lines.append("[-] Income: no broker recorded a movement this year.")

    else:
        lines.append(
            f"[+] Income on record since {income.since}: "
            f"{_money(income.dividends)} dividends, {_money(income.capital_gains)} "
            f"capital gains paid out, {_money(income.interest)} interest"
            + (f", {_money(income.charges)} charges" if income.charges else "")
            + ". Growth already includes what was paid after each first reading."
        )

        if review.unlogged:
            lines.append(
                f"[*] {review.unlogged} account(s) keep no movement log, so their "
                "income is not in that line."
            )

    lines.extend(
        f"[!] {_money(amount)} of movements typed {kind!r} were not classified; if "
        "they were deposits, growth is too high by that much."
        for kind, amount in income.unknown
    )

    if fees.amount:
        lines.append(
            f"[+] Fund fees: about {_money(fees.amount)} over the days above, from "
            "[FEES] expense_ratios. Already inside growth."
        )

    if fees.unpriced:
        lines.append(
            "[-] No stated expense ratio, so no fee counted: "
            + ", ".join(fees.unpriced)
        )

    if saving is None:
        lines.append(
            f"[-] Savings rate: no full month of {review.year} has been read. Run "
            "`stonksmith monarch -M cashflow`."
        )

    else:
        rate: str = f"{saving.rate:.0%} of income" if saving.rate is not None else "-"
        lines.append(
            f"[+] Saved {_money(saving.saved)} of {_money(saving.income)} income "
            f"({rate}) over {saving.months} full month(s), {saving.first[:7]} to "
            f"{saving.last[:7]}"
        )

    return lines


def report(
    review: Review, benchmark: Benchmark | None = None, problem: str = ""
) -> tuple[list[str], bool]:
    """
    The year, as lines.
    :param review: The year
    :param benchmark: The index fund to compare with, or None
    :param problem: Why there is no benchmark, or "" when none was asked for
    :return: (lines to print; whether the run should exit non-zero)
    :rtype: tuple[list[str], bool]
    """

    lines: list[str] = [
        f"[-] Could not read {name}: {reason}. Its money is missing below."
        for name, reason in review.unreadable
    ]
    lines.extend(
        f"[-] {label} is not in {CURRENCY}, so it is left out."
        for label in review.foreign
    )

    if not review.accounts:
        lines.append(f"[-] No account was read during {review.year}.")
        return lines, True

    lines += _headline(review)

    if review.split:
        lines += _benchmark_lines(review, benchmark, problem)

    lines += _account_lines(review)
    lines += _income_lines(review)

    return lines, bool(review.unreadable)


def run(
    portfolio: Portfolio, year: int, today: dt.date, cashflow: CashFlow | None
) -> tuple[list[str], bool]:
    """
    Review a year against the operator's own settings.

    The price feed failing costs the comparison and nothing else, so it is
    printed and does not fail the run. A broker that would not open does.
    :param portfolio: The workspace, read with its holdings history
    :param year: The year
    :param today: The day it runs
    :param cashflow: What Monarch reported, or None
    :return: (lines to print; whether the run should exit non-zero)
    :rtype: tuple[list[str], bool]
    """

    from stonksmith.etc.cashflow import unmatched_lines
    from stonksmith.etc.config import get_expense_ratios, get_review_benchmark

    ratios, refused = get_expense_ratios()
    symbol, problem = get_review_benchmark()
    review: Review = build_review(
        portfolio=portfolio,
        year=year,
        today=today,
        ratios=ratios,
        cashflow=cashflow,
    )
    benchmark: Benchmark | None = None

    if symbol and review.split:
        try:
            benchmark = fetch_benchmark(
                symbol=symbol,
                start=min(one.opened for one in review.split),
                end=max(one.closed for one in review.split),
            )

        except QuotesUnavailable as e:
            problem = f"{symbol}: {e}"

    lines, failed = report(review=review, benchmark=benchmark, problem=problem)
    lines.extend(
        f"[-] Unreadable [FEES] expense_ratios line, skipped: {line}"
        for line in refused
    )

    # A misspelt group is counted as spending, which the savings rate hides.
    if cashflow is not None and review.saving is not None:
        lines.extend(unmatched_lines(cashflow=cashflow))

    return lines, failed
