# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""
Losses in taxable accounts worth harvesting, and what would turn each into a wash sale.

``stonksmithdb harvest`` prints this. Selling a position at a loss in a taxable
account books the loss against gains, and against some ordinary income -- unless
the same security is bought within 30 days either side of the sale. Then the
loss is a wash sale (IRC 1091) and is deferred into the new shares. When the buy
lands in an IRA, there are no new taxable shares to defer it into, and Rev. Rul.
2008-5 says the loss is simply gone.

That is the part no single broker can check. Each one sees its own trades, so
the brokerage that would report the sale cannot see the Roth reinvesting a
dividend into the same fund, or the monthly deposit into a manual account that
buys it on the 15th. This module reads every account in the workspace and names
each of those, beside the loss it would cost.

**A report, not advice and not a trade.** It never says to sell. It states
losses, the purchases in the window, and the first day a repurchase is clear.
Whether two different funds that follow one index are "substantially identical"
is a question the IRS has not answered, so a shared ``[ALLOCATION] tracks``
label is a caution, never a conflict.

Like ``etc.audit``, the module is a model and a printer: ``build_harvest`` takes
every setting and the date as arguments, and only ``run`` reads the config.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from stonksmith.etc.portfolio import account_label, as_date, normalize_label

if TYPE_CHECKING:
    from collections.abc import Container, Iterable

    from stonksmith.etc.portfolio import HoldingRow, Portfolio, TransactionRow

#: Days either side of a sale in which a purchase makes it a wash sale.
WINDOW_DAYS: int = 30

#: How far back a reinvested dividend still says the account reinvests.
#: Most funds pay quarterly or yearly, so a year and a little.
REINVEST_LOOKBACK_DAYS: int = 400

#: How far the units rebuilt from the movements may sit from the units held
#: and still be the same position. Fractional shares are printed to six places.
UNIT_SLACK: float = 0.001

#: What a losses-against-income line says, from IRC 1211(b).
ORDINARY_LIMIT: str = (
    "Net capital losses offset up to $3,000 of ordinary income a year "
    "($1,500 married filing separately); the rest carries forward."
)

#: Words in a movement's type that make it a purchase. Sources spell types
#: their own way -- SnapTrade's BUY and REI, a 529 portal's "Contribution" --
#: so this is a substring match on the upper-cased type.
ACQUIRES: tuple[str, ...] = ("BUY", "REI", "REINVEST", "PURCHASE", "CONTRIBUTION")

#: Words that make it a reinvested dividend, a purchase nobody placed.
REINVESTS: tuple[str, ...] = ("REI", "REINVEST", "DRIP")

#: Words that make it a sale.
DISPOSES: tuple[str, ...] = ("SELL", "SOLD", "REDEMPTION", "REDEEM")

#: The identity of one position: broker, account key, symbol.
type PositionKey = tuple[str, str, str]

#: SHORT, LONG or UNKNOWN: how long a lot has been held.
SHORT: str = "short-term"
LONG: str = "long-term"
UNKNOWN: str = "holding period unknown"


@dataclass(frozen=True, slots=True)
class Lot:
    """Shares bought together, still held, and what they are worth today."""

    acquired: dt.date | None
    units: float
    cost: float
    value: float
    term: str = UNKNOWN

    @property
    def gain(self) -> float:
        """
        What selling this lot today would realise. Negative is a loss.
        :return: The gain
        :rtype: float
        """

        return self.value - self.cost


@dataclass(frozen=True, slots=True)
class Purchase:
    """One purchase that would make a sale today a wash sale, or might."""

    account: str
    symbol: str
    when: str
    detail: str

    #: Whether the account is one the operator called taxable. A purchase
    #: anywhere else does not defer the loss: it ends it.
    taxable: bool


@dataclass(frozen=True, slots=True)
class Candidate:
    """One position in a taxable account, at a loss worth naming."""

    account: str
    symbol: str

    #: The lots at a loss, when the movements account for every unit held.
    #: Empty when the loss is the position's own, from its cost basis alone.
    lots: tuple[Lot, ...]

    #: The loss by holding period, each as a negative number.
    by_term: dict[str, float]

    #: Purchases inside the window: each makes a sale today a wash sale.
    conflicts: tuple[Purchase, ...] = ()

    #: Purchases that might, and holdings that could be bought into later.
    cautions: tuple[Purchase, ...] = ()

    @property
    def loss(self) -> float:
        """
        What the harvest would realise, as a negative number.
        :return: The loss
        :rtype: float
        """

        return sum(self.by_term.values())


@dataclass(frozen=True, slots=True)
class Scheduled:
    """A purchase the operator's own config says will happen every month."""

    account: str
    symbol: str

    #: Day of the month, or None for the last day.
    day: int | None
    source: str

    #: (broker, account key) where the account can be named taxable -- a
    #: manual account can -- or None for one that never is, the TSP.
    identity: tuple[str, str] | None = None


@dataclass(frozen=True, slots=True)
class Harvest:
    """Everything the finder found, ready to print."""

    today: dt.date
    candidates: tuple[Candidate, ...]
    floor: float

    #: Taxable accounts that matched, by label.
    taxable: tuple[str, ...]

    #: ``[TAX] taxable_accounts`` lines that matched no account.
    unmatched: tuple[str, ...] = ()

    #: Every account label in the workspace, for an operator with none declared.
    labels: tuple[str, ...] = ()

    #: Positions in a taxable account that could not be checked, and why.
    unchecked: tuple[str, ...] = ()

    #: Positions in a taxable account at a loss smaller than the floor.
    below_floor: int = 0
    unreadable: tuple[str, ...] = field(default_factory=tuple)

    @property
    def clear_on(self) -> dt.date:
        """
        The first day a repurchase after a sale today is outside the window.
        :return: The date
        :rtype: dt.date
        """

        return self.today + dt.timedelta(days=WINDOW_DAYS + 1)


def _has(tx_type: str | None, words: tuple[str, ...]) -> bool:
    """
    Whether a movement's type contains any of the words.
    :param tx_type: The type as the source spelt it
    :param words: Upper-case fragments
    :return: True on a match
    :rtype: bool
    """

    upper: str = (tx_type or "").upper()

    return any(word in upper for word in words)


def is_acquisition(row: TransactionRow) -> bool:
    """
    Whether a movement bought units, reinvested dividends included.

    A sale is checked first, so "Sell to cover purchase" reads as a sale.
    :param row: The movement
    :return: True when it added units
    :rtype: bool
    """

    return (
        bool(row.symbol)
        and not _has(row.tx_type, DISPOSES)
        and _has(row.tx_type, ACQUIRES)
        and abs(row.units or 0.0) > 0
    )


def _when(row: TransactionRow) -> dt.date | None:
    """
    When a movement traded, or settled where the trade date is missing.
    :param row: The movement
    :return: The date, or None when neither is readable
    :rtype: dt.date | None
    """

    return as_date(row.traded_on) or as_date(row.processed_on)


def term_of(acquired: dt.date | None, today: dt.date) -> str:
    """
    Whether a lot sold today is long-term: held more than a year.

    The holding period starts the day after purchase, so a lot bought on
    2025-03-10 is long-term from 2026-03-11. A lot bought on 29 February goes
    long-term on 1 March, the day after its anniversary would have been.
    :param acquired: When it was bought, or None
    :param today: The day of the sale
    :return: LONG, SHORT or UNKNOWN
    :rtype: str
    """

    if acquired is None:
        return UNKNOWN

    try:
        anniversary: dt.date = acquired.replace(year=acquired.year + 1)

    except ValueError:
        anniversary = dt.date(acquired.year + 1, 2, 28)

    return LONG if today > anniversary else SHORT


def rebuild_lots(
    holding: HoldingRow, movements: Iterable[TransactionRow], today: dt.date
) -> list[Lot] | None:
    """
    The lots behind a position, first in first out, if the movements allow it.

    Only when the purchases and sales recorded account for every unit held,
    and every purchase states what it cost. Anything else -- a transfer in, a
    split, history older than the source's window -- leaves the units short or
    over, and a lot list built on it would date a loss to the wrong year. Then
    this answers None and the caller falls back to the position's own basis,
    and says so.

    First in first out because it is what a broker assumes when told nothing;
    a sale by specific lot can harvest more, and that is the operator's choice.
    :param holding: The position, with units and a value
    :param movements: Every movement for this position, in any order
    :param today: The day of the sale, for the holding period
    :return: The lots still held, oldest first, or None
    :rtype: list[Lot] | None
    """

    if not holding.units or holding.value is None:
        return None

    open_lots: list[_OpenLot] = []

    for row in sorted(movements, key=lambda row: _when(row) or dt.date.min):
        units: float = abs(row.units or 0.0)

        if is_acquisition(row):
            cost: float | None = (
                abs(row.value)
                if row.value
                else (units * row.price if row.price is not None else None)
            )

            if cost is None:
                return None

            open_lots.append(_OpenLot(acquired=_when(row), units=units, cost=cost))

        elif _has(row.tx_type, DISPOSES) and not _consume(open_lots, units):
            return None

    held: float = sum(lot.units for lot in open_lots)

    if abs(held - holding.units) > UNIT_SLACK:
        return None

    price: float = holding.value / holding.units

    return [
        Lot(
            acquired=lot.acquired,
            units=lot.units,
            cost=lot.cost,
            value=lot.units * price,
            term=term_of(lot.acquired, today=today),
        )
        for lot in open_lots
    ]


@dataclass(slots=True)
class _OpenLot:
    """A lot while the movements are replayed: mutable, since sales shrink it."""

    acquired: dt.date | None
    units: float
    cost: float


def _consume(open_lots: list[_OpenLot], units: float) -> bool:
    """
    Take units off the oldest lots, scaling the cost of a lot sold in part.
    :param open_lots: The lots, oldest first, changed in place
    :param units: How many were sold
    :return: False when more were sold than the movements ever bought
    :rtype: bool
    """

    left: float = units

    while left > UNIT_SLACK:
        if not open_lots:
            return False

        lot: _OpenLot = open_lots[0]

        if lot.units <= left + UNIT_SLACK:
            open_lots.pop(0)
            left -= lot.units
            continue

        lot.cost *= (lot.units - left) / lot.units
        lot.units -= left
        left = 0.0

    return True


def _position_loss(
    holding: HoldingRow,
    movements: list[TransactionRow],
    today: dt.date,
) -> tuple[tuple[Lot, ...], dict[str, float], bool] | None:
    """
    The loss in one position: by lot where possible, as a whole otherwise.
    :param holding: The position
    :param movements: Its movements
    :param today: The day of the sale
    :return: (the losing lots, the loss by term, whether harvesting them sells
        every unit held), or None with nothing to go on
    :rtype: tuple[tuple[Lot, ...], dict[str, float], bool] | None
    """

    lots: list[Lot] | None = rebuild_lots(
        holding=holding, movements=movements, today=today
    )

    if lots is not None:
        losing: tuple[Lot, ...] = tuple(lot for lot in lots if lot.gain < 0)
        by_term: dict[str, float] = {}

        for lot in losing:
            by_term[lot.term] = by_term.get(lot.term, 0.0) + lot.gain

        return losing, by_term, len(losing) == len(lots)

    if holding.cost_basis is None or holding.value is None:
        return None

    gain: float = holding.value - holding.cost_basis

    return (), ({UNKNOWN: gain} if gain < 0 else {}), True


@dataclass(frozen=True, slots=True)
class _Book:
    """What the finder reads, indexed once."""

    holdings: tuple[HoldingRow, ...]
    movements: dict[PositionKey, list[TransactionRow]]
    purchases: tuple[TransactionRow, ...]
    taxable: frozenset[tuple[str, str]]
    tracks: dict[str, str]
    scheduled: tuple[Scheduled, ...]
    today: dt.date


def _is_taxable(book: _Book, broker: str, key: str) -> bool:
    """
    Whether an account is one the operator called taxable.
    :param book: The index
    :param broker: The account's broker
    :param key: Its account key
    :return: True when it is
    :rtype: bool
    """

    return (broker, key) in book.taxable


def _recent(
    book: _Book, candidate: HoldingRow, lots: tuple[Lot, ...], whole: bool
) -> list[Purchase]:
    """
    Purchases of the same symbol in the last 30 days, in any account.

    A purchase in the candidate's own account is a replacement only when it is
    not among the shares being sold. Sold by lot, those are the losing lots,
    and a recent lot sitting at a gain stays behind and replaces them. Sold
    whole, with no lots to go on, every share in the account goes and none of
    its own purchases replace anything.
    :param book: The index
    :param candidate: The position to sell
    :param lots: The losing lots being sold, or empty when sold whole
    :param whole: Whether the sale takes every unit in the account
    :return: The conflicts
    :rtype: list[Purchase]
    """

    start: dt.date = book.today - dt.timedelta(days=WINDOW_DAYS)
    sold: set[dt.date | None] = {lot.acquired for lot in lots}
    found: list[Purchase] = []

    for row in book.purchases:
        when: dt.date | None = _when(row)

        if row.symbol != candidate.symbol or when is None or not start <= when:
            continue

        own: bool = (row.broker, row.account_key) == (
            candidate.broker,
            candidate.account_key,
        )

        if own and (whole or when in sold):
            continue

        found.append(
            Purchase(
                account=row.account,
                symbol=row.symbol or "",
                when=when.isoformat(),
                detail=f"{abs(row.units or 0.0):g} units bought ({row.tx_type})",
                taxable=_is_taxable(book, row.broker, row.account_key),
            )
        )

    return found


def _reinvesting(book: _Book, candidate: HoldingRow, whole: bool) -> list[Purchase]:
    """
    Accounts that reinvested a dividend in this symbol within the last year.

    The next dividend is a purchase nobody places, and it lands in the window
    as surely as one somebody did. The candidate's own account counts only
    when shares stay behind to earn one.
    :param book: The index
    :param candidate: The position to sell
    :param whole: Whether the sale takes every unit in the account
    :return: One entry per account, newest reinvestment
    :rtype: list[Purchase]
    """

    symbol: str = candidate.symbol or ""
    own: tuple[str, str] = (candidate.broker, candidate.account_key)
    start: dt.date = book.today - dt.timedelta(days=REINVEST_LOOKBACK_DAYS)
    latest: dict[tuple[str, str], tuple[dt.date, TransactionRow]] = {}

    for row in book.purchases:
        when: dt.date | None = _when(row)

        if row.symbol != symbol or when is None or when < start:
            continue

        key = (row.broker, row.account_key)

        if not _has(row.tx_type, REINVESTS) or (whole and key == own):
            continue

        if key not in latest or latest[key][0] < when:
            latest[key] = (when, row)

    return [
        Purchase(
            account=row.account,
            symbol=symbol,
            when=when.isoformat(),
            detail="reinvests dividends; the next one is a purchase",
            taxable=_is_taxable(book, row.broker, row.account_key),
        )
        for when, row in latest.values()
    ]


def _scheduled(book: _Book, symbols: set[str]) -> list[Purchase]:
    """
    Monthly purchases the config itself schedules, of any of these symbols.
    :param book: The index
    :param symbols: The symbols to look for
    :return: One entry per schedule
    :rtype: list[Purchase]
    """

    return [
        Purchase(
            account=plan.account,
            symbol=plan.symbol,
            when=f"day {plan.day} monthly" if plan.day else "month end",
            detail=f"recurring purchase ({plan.source})",
            taxable=plan.identity is not None and plan.identity in book.taxable,
        )
        for plan in book.scheduled
        if plan.symbol in symbols
    ]


def _siblings(book: _Book, symbol: str) -> set[str]:
    """
    Other symbols the operator says follow the same index.
    :param book: The index
    :param symbol: The symbol
    :return: The others, without it
    :rtype: set[str]
    """

    index: str | None = book.tracks.get(symbol)

    if index is None:
        return set()

    return {other for other, label in book.tracks.items() if label == index} - {symbol}


def _cautions(book: _Book, candidate: HoldingRow) -> list[Purchase]:
    """
    What might make the sale a wash sale, or could later.

    Two kinds. Another account holding the same symbol is not a conflict
    today -- holding is not buying -- but any purchase there in the next 30
    days is, an automatic contribution included. And a different symbol that
    follows the same declared index may or may not be "substantially
    identical"; the IRS has not said, so it is named and not judged.
    :param book: The index
    :param candidate: The position to sell
    :return: The cautions
    :rtype: list[Purchase]
    """

    symbol: str = candidate.symbol or ""
    siblings: set[str] = _siblings(book, symbol)
    start: dt.date = book.today - dt.timedelta(days=WINDOW_DAYS)
    found: list[Purchase] = []
    seen: set[tuple[str, str, str]] = set()

    for row in book.holdings:
        identity = (row.broker, row.account_key, row.symbol or "")

        if identity in seen or not row.symbol:
            continue

        same: bool = row.symbol == symbol
        own: bool = (row.broker, row.account_key) == (
            candidate.broker,
            candidate.account_key,
        )

        if (same and own) or not (same or row.symbol in siblings):
            continue

        seen.add(identity)
        found.append(
            Purchase(
                account=row.account,
                symbol=row.symbol,
                when="held",
                detail=(
                    "also held here; a purchase in the window would count"
                    if same
                    else f"follows {book.tracks[symbol]} too; may be "
                    "substantially identical"
                ),
                taxable=_is_taxable(book, row.broker, row.account_key),
            )
        )

    for row in book.purchases:
        when: dt.date | None = _when(row)

        if row.symbol in siblings and when is not None and start <= when:
            found.append(
                Purchase(
                    account=row.account,
                    symbol=row.symbol or "",
                    when=when.isoformat(),
                    detail=(
                        f"bought; follows {book.tracks[symbol]} too, so may be "
                        "substantially identical"
                    ),
                    taxable=_is_taxable(book, row.broker, row.account_key),
                )
            )

    found.extend(_scheduled(book, siblings))

    return found


def _candidate(book: _Book, holding: HoldingRow) -> Candidate | str | None:
    """
    One taxable position, as a candidate, a reason it was not checked, or None.
    :param book: The index
    :param holding: The position
    :return: The candidate; or a line saying why it could not be checked; or
        None when it is not at a loss
    :rtype: Candidate | str | None
    """

    symbol: str = holding.symbol or ""
    found = _position_loss(
        holding=holding,
        movements=book.movements.get((holding.broker, holding.account_key, symbol), []),
        today=book.today,
    )

    if found is None:
        return (
            f"{symbol} in {holding.account}: no cost basis and no full purchase history"
        )

    lots, by_term, whole = found

    if not by_term:
        return None

    conflicts: list[Purchase] = _recent(book, holding, lots, whole)
    conflicts.extend(_reinvesting(book, holding, whole))
    conflicts.extend(_scheduled(book, {symbol}))

    return Candidate(
        account=holding.account,
        symbol=symbol,
        lots=lots,
        by_term=by_term,
        conflicts=tuple(conflicts),
        cautions=tuple(_cautions(book, holding)),
    )


def match_taxable(
    portfolio: Portfolio, labels: list[str], aliases: dict[str, str]
) -> tuple[frozenset[tuple[str, str]], tuple[str, ...]]:
    """
    Which accounts ``[TAX] taxable_accounts`` names, and which lines named none.

    A line names an account under the label the broker gave it or under the
    alias the operator gave it. The portfolio has already been renamed by the
    time this runs, so the broker's label is rebuilt from the alias table --
    the trap ``unmatched_aliases`` documents. A line that names nothing is
    returned rather than dropped: a typo here makes a brokerage silently not
    taxable, and the report would then say there was nothing to harvest.
    :param portfolio: What the workspace holds, aliases applied
    :param labels: The configured lines
    :param aliases: ``[ACCOUNTS] aliases``, label to display name
    :return: (the (broker, account key) of each account named, the lines that
        named nothing)
    :rtype: tuple[frozenset[tuple[str, str]], tuple[str, ...]]
    """

    wanted: set[str] = {normalize_label(label=label) for label in labels}

    # Each original label, keyed by what it was renamed to, so an account
    # shown under its alias can be found under the label it had before.
    renamed: dict[str, set[str]] = {}

    for label, name in aliases.items():
        source: str = label.partition("/")[0].strip()
        renamed.setdefault(normalize_label(label=f"{source} / {name}"), set()).add(
            normalize_label(label=label)
        )

    matched: set[tuple[str, str]] = set()
    used: set[str] = set()

    for row in portfolio.accounts:
        shown: str = normalize_label(label=account_label(row=row))
        names: set[str] = {shown} | renamed.get(shown, set())
        hit: set[str] = names & wanted

        if hit:
            matched.add((row.broker, row.account_key))
            used |= hit

    return frozenset(matched), tuple(
        label for label in labels if normalize_label(label=label) not in used
    )


def build_harvest(
    portfolio: Portfolio,
    taxable: frozenset[tuple[str, str]],
    today: dt.date,
    floor: float = 100.0,
    tracks: dict[str, str] | None = None,
    scheduled: Iterable[Scheduled] = (),
    unmatched: Iterable[str] = (),
) -> Harvest:
    """
    Find the losses in the taxable accounts, and what stands in the way of each.
    :param portfolio: What the workspace holds
    :param taxable: (broker, account key) of each taxable account
    :param today: The day a sale would happen
    :param floor: The smallest loss worth naming, in dollars
    :param tracks: Symbol to index, ``[ALLOCATION] tracks``
    :param scheduled: Monthly purchases the config schedules
    :param unmatched: ``[TAX] taxable_accounts`` lines that named nothing
    :return: The findings
    :rtype: Harvest
    """

    movements: dict[PositionKey, list[TransactionRow]] = {}

    for row in portfolio.transactions:
        if row.symbol:
            movements.setdefault((row.broker, row.account_key, row.symbol), []).append(
                row
            )

    book = _Book(
        holdings=tuple(row for row in portfolio.holdings if row.currency == "USD"),
        movements=movements,
        purchases=tuple(row for row in portfolio.transactions if is_acquisition(row)),
        taxable=taxable,
        tracks=tracks or {},
        scheduled=tuple(scheduled),
        today=today,
    )

    candidates: list[Candidate] = []
    unchecked: list[str] = []
    below: int = 0

    for holding in book.holdings:
        if not holding.symbol or (holding.broker, holding.account_key) not in taxable:
            continue

        found: Candidate | str | None = _candidate(book, holding)

        if isinstance(found, str):
            unchecked.append(found)

        elif found is not None and -found.loss >= floor:
            candidates.append(found)

        elif found is not None:
            below += 1

    return Harvest(
        today=today,
        candidates=tuple(sorted(candidates, key=lambda found: found.loss)),
        floor=floor,
        taxable=tuple(
            sorted(
                {
                    account_label(row=row)
                    for row in portfolio.accounts
                    if (row.broker, row.account_key) in taxable
                }
            )
        ),
        unmatched=tuple(unmatched),
        labels=tuple(sorted({account_label(row=row) for row in portfolio.accounts})),
        unchecked=tuple(unchecked),
        below_floor=below,
        unreadable=tuple(f"{name} ({reason})" for name, reason in portfolio.unreadable),
    )


def _money(amount: float) -> str:
    """
    Dollars, to the cent, with separators and a sign for a loss.
    :param amount: The figure
    :return: It, formatted
    :rtype: str
    """

    return f"-${-amount:,.2f}" if amount < 0 else f"${amount:,.2f}"


def _purchase_line(found: Purchase, marker: str) -> str:
    """
    One conflict or caution, as a line.
    :param found: The purchase
    :param marker: "[-]" or "[!]"
    :return: The line
    :rtype: str
    """

    lost: str = (
        ""
        if found.taxable
        else " -- not a taxable account, so the loss is lost for good"
    )

    return (
        f"      {marker} {found.symbol} in {found.account}, {found.when}: "
        f"{found.detail}{lost if marker == '[-]' else ''}"
    )


def _candidate_lines(found: Candidate, clear_on: dt.date) -> list[str]:
    """
    One candidate, its terms and everything in its way.
    :param found: The candidate
    :param clear_on: The first day a repurchase is outside the window
    :return: Lines to print
    :rtype: list[str]
    """

    terms: str = ", ".join(
        f"{_money(found.by_term[term])} {term}"
        for term in (SHORT, LONG, UNKNOWN)
        if term in found.by_term
    )
    basis: str = (
        f"{len(found.lots)} lot{'s' if len(found.lots) != 1 else ''} at a loss, FIFO"
        if found.lots
        else "whole position, from its cost basis"
    )
    lines: list[str] = [
        (
            f"[{'-' if found.conflicts else '+'}] {found.symbol} in "
            f"{found.account}: {_money(found.loss)} ({terms}; {basis})"
        )
    ]

    lines.extend(_purchase_line(purchase, "[-]") for purchase in found.conflicts)
    lines.extend(_purchase_line(purchase, "[!]") for purchase in found.cautions)

    if found.conflicts:
        lines.append(
            "      A sale today would be a wash sale. Clear the purchases above "
            "first, or wait until they fall out of the window."
        )

    lines.append(
        f"      After a sale today, buy no {found.symbol} in any account, "
        f"reinvested dividends included, before {clear_on.isoformat()}."
    )

    return lines


def _no_taxable_lines(harvest: Harvest) -> list[str]:
    """
    What to say when no account is taxable.
    :param harvest: The findings
    :return: Lines to print
    :rtype: list[str]
    """

    lines: list[str] = [
        (
            "[-] No taxable accounts declared, so nothing was checked. Name them "
            'under [TAX] taxable_accounts, one "Source / Account" label per line.'
        )
    ]

    if harvest.labels:
        lines.append("[*] Accounts in this workspace:")
        lines.extend(f"    {label}" for label in harvest.labels)

    return lines


def report(harvest: Harvest) -> list[str]:
    """
    The findings as the lines ``stonksmithdb harvest`` prints.
    :param harvest: The findings
    :return: Lines, each with the shell's usual prefix
    :rtype: list[str]
    """

    lines: list[str] = []

    if not harvest.taxable:
        lines.extend(_no_taxable_lines(harvest))

    else:
        total: float = sum(found.loss for found in harvest.candidates)
        clean: int = sum(1 for found in harvest.candidates if not found.conflicts)
        lines.append(
            f"[*] Harvest: {len(harvest.candidates)} position"
            f"{'s' if len(harvest.candidates) != 1 else ''} at a loss of at least "
            f"{_money(harvest.floor)} in {len(harvest.taxable)} taxable account"
            f"{'s' if len(harvest.taxable) != 1 else ''}, {_money(total)} in all; "
            f"{clean} clear of the wash-sale rule today"
        )

        for found in harvest.candidates:
            lines.extend(_candidate_lines(found, harvest.clear_on))

        if harvest.below_floor:
            lines.append(
                f"[*] {harvest.below_floor} more at a loss under "
                f"{_money(harvest.floor)} ([TAX] min_loss)."
            )

        if harvest.candidates:
            lines.append(f"[*] {ORDINARY_LIMIT}")
            lines.append(
                "[*] A report, not advice: it never sells, and specific-lot "
                "sales or a tax adviser may do better."
            )

    lines.extend(f"[-] Not checked, {reason}." for reason in harvest.unchecked)
    lines.extend(
        f"[-] [TAX] taxable_accounts line matches no account: {label}"
        for label in harvest.unmatched
    )
    lines.extend(
        f"[-] {label} could not be read; its purchases were not checked."
        for label in harvest.unreadable
    )

    return lines


def scheduled_purchases(
    stored: Container[str] = (),
) -> tuple[list[Scheduled], list[str]]:
    """
    The monthly purchases the config schedules: manual deposits and the TSP.

    A manual account's deposit buys the first symbol it lists, the one the
    manual module estimates it into.
    :param stored: The manual account keys the workspace already has
    :return: (the schedules, the ``[MANUAL] contributions`` lines that did not parse)
    :rtype: tuple[list[Scheduled], list[str]]
    """

    from stonksmith.etc.config import (
        get_manual_accounts,
        get_manual_contributions,
        get_tsp_contribution_day,
        get_tsp_contributions,
        get_tsp_fund,
        manual_account_key,
        manual_holdings_by_account,
    )

    held, _ = get_manual_accounts()
    contributions, refused = get_manual_contributions()
    accounts = manual_holdings_by_account(held)
    found: list[Scheduled] = [
        Scheduled(
            account=name,
            symbol=accounts[name][0].symbol,
            day=plan.day,
            source="[MANUAL] contributions",
            identity=("manual", manual_account_key(accounts[name], stored)),
        )
        for name, plan in contributions.items()
        if name in accounts
    ]

    fund: str = get_tsp_fund()

    if fund and any(get_tsp_contributions()):
        found.append(
            Scheduled(
                account="TSP",
                symbol=fund,
                day=get_tsp_contribution_day(),
                source="[TSP] contributions",
            )
        )

    return found, refused


def run(portfolio: Portfolio, today: dt.date) -> tuple[list[str], bool]:
    """
    Find harvestable losses under the operator's own settings.

    Fails only where the findings could be wrong, as ``audit`` does: a broker
    that would not open hides its purchases, and a purchase nobody could see is
    exactly the wash sale this exists to catch. A conflict is a finding, and
    exits zero.
    :param portfolio: What the workspace holds
    :param today: The day a sale would happen
    :return: (lines to print; whether the run should exit non-zero)
    :rtype: tuple[list[str], bool]
    """

    from stonksmith.etc.config import (
        get_account_aliases,
        get_harvest_floor,
        get_index_tracking,
        get_taxable_accounts,
    )

    taxable, unmatched = match_taxable(
        portfolio=portfolio,
        labels=get_taxable_accounts(),
        aliases=get_account_aliases(),
    )
    scheduled, refused = scheduled_purchases(
        stored={row.account_key for row in portfolio.accounts if row.broker == "manual"}
    )

    lines: list[str] = report(
        build_harvest(
            portfolio=portfolio,
            taxable=taxable,
            today=today,
            floor=get_harvest_floor(),
            tracks=get_index_tracking(),
            scheduled=scheduled,
            unmatched=unmatched,
        )
    )

    lines.extend(
        f"[-] Unreadable [MANUAL] contributions line, so its purchases were not "
        f"checked: {line}"
        for line in refused
    )

    return lines, bool(portfolio.unreadable)
