# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""
Where the money sits across every account, what it holds twice, and what it costs.

``stonksmithdb audit`` prints this. Each broker shows its own accounts, so
nothing else in the tool -- or at any one broker -- shows three things that
only exist across all of them together:

* **the mix**, by the asset classes the operator declared, against their
  targets, with every symbol nobody has classified named rather than left
  inside an "(unclassified)" total;
* **overlap**, which is two kinds: one symbol held in several accounts, and
  several symbols that follow one index -- FXAIX at one broker, VOO at another
  and the TSP C Fund are three rows and one S&P 500;
* **fees**, as dollars a year, with the funds above a stated threshold named
  and the funds nobody has looked up counted, because a fund with no stated
  ratio is not a free one.

A report, not advice. It states distances and costs; it never says what to
sell, because the cheaper fund is often not on a 401k's menu.

The module is a model and a printer, and reads no config itself except in
``run``: ``build_audit`` takes every setting as an argument, which is what lets
the tests state the portfolio and the settings side by side.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from stonksmith.etc.brief import UNCLASSIFIED, Allocation, allocation_breakdown

if TYPE_CHECKING:
    from collections.abc import Iterable

    from stonksmith.etc.portfolio import HoldingRow, Portfolio

#: What a holding with no symbol is called, as the brief calls it.
NO_SYMBOL: str = "(no symbol)"

#: What positions are grouped by: the symbol, or for a position with none,
#: the (broker, account key) of the account holding it.
type GroupKey = str | tuple[str, str]

#: The smallest gap between the accounts and their positions worth a line.
CENT: float = 0.005

#: How many of the largest holdings the mix names by symbol.
TOP_HOLDINGS: int = 5

#: How far the targets may sum from a hundred before the audit says so. Half a
#: point, so 33.3 three times is not reported as a missing class.
TARGET_SLACK: float = 0.5


@dataclass(frozen=True, slots=True)
class Holding:
    """One symbol, summed across every account that holds it."""

    symbol: str
    value: float

    #: Every account holding it, by display name, in the order first seen. One
    #: entry per account *identity* -- (broker, account key) -- so two accounts
    #: an alias gave one name are two entries here, and the name may repeat.
    accounts: tuple[str, ...]
    asset_class: str = UNCLASSIFIED

    #: The index it follows, or None where nothing was declared.
    tracks: str | None = None

    #: Its expense ratio in percent, or None where nothing was declared --
    #: which is not zero, on the brief's rule: a fund nobody has looked up is
    #: not a free fund.
    ratio: float | None = None

    @property
    def annual_fee(self) -> float | None:
        """
        What the ratio costs a year on what is held, in dollars.
        :return: The fee, or None when the ratio is unknown
        :rtype: float | None
        """

        return None if self.ratio is None else self.value * self.ratio / 100


@dataclass(frozen=True, slots=True)
class Overlap:
    """Several symbols following one index, which is one holding to the market."""

    index: str
    holdings: tuple[Holding, ...]
    value: float
    share: float

    #: The cheapest stated ratio in the group, and the symbol that has it, or
    #: None when no member has a ratio.
    cheapest: Holding | None = None

    #: What the members with a stated ratio cost a year now, and what the same
    #: money would cost at the cheapest ratio among them. Both cover only the
    #: members with a ratio, so the difference compares like with like.
    fee: float = 0.0
    at_cheapest: float = 0.0


@dataclass(frozen=True, slots=True)
class Audit:
    """Everything the audit found, ready to print."""

    #: What the positions are worth, in the one currency audited. Every share
    #: the audit prints is of this figure, and says so.
    invested: float
    currency: str

    #: What the accounts say the money is. Differs from ``invested`` by cash
    #: sitting in a balance and in no position, which is stated rather than
    #: folded into shares that would otherwise silently leave it out.
    total: float
    account_count: int

    holdings: tuple[Holding, ...]
    mix: tuple[Allocation, ...]
    band: float

    #: One symbol in more than one account.
    spread: tuple[Holding, ...]
    overlaps: tuple[Overlap, ...]

    #: Above the threshold, largest annual fee first.
    flagged: tuple[Holding, ...]
    threshold: float

    #: No stated ratio, largest first.
    unpriced: tuple[Holding, ...]
    fee: float
    fee_value: float

    #: Positions left out: another currency, or no value reported.
    skipped: int = 0

    #: Whether every account and every position in the audited currency stated
    #: a value. Only then is the gap between the two cash or borrowing; with
    #: one missing it is as likely to be the missing figure.
    complete: bool = True

    #: Accounts in the audited currency with a value and no position at all --
    #: a pre-aggregated 529, say. Their money is in ``total`` only.
    balance_only: int = 0

    #: What those accounts report between them -- their own subtotal, not
    #: ``total``, which also carries accounts whose positions were read.
    balance_only_value: float = 0.0
    target_sum: float | None = None
    unreadable: tuple[str, ...] = field(default_factory=tuple)

    @property
    def fee_ratio(self) -> float | None:
        """
        The value-weighted expense ratio over the funds with a stated one.

        Weighted rather than averaged across symbols, on the brief's reasoning:
        a costly fund held in small size is a small cost.
        :return: The ratio in percent, or None when no fund has one
        :rtype: float | None
        """

        return self.fee / self.fee_value * 100 if self.fee_value else None


def _held(rows: Iterable[HoldingRow], currency: str) -> tuple[list[HoldingRow], int]:
    """
    The positions that can be summed, and how many could not.

    Another currency is left out rather than added at face value, and a
    position with no value is left out rather than added as nothing. Both are
    counted so the report can say its total is short by them.
    :param rows: Every position
    :param currency: The one currency to audit
    :return: (the positions kept, how many were left out)
    :rtype: tuple[list[HoldingRow], int]
    """

    kept: list[HoldingRow] = []
    skipped: int = 0

    for row in rows:
        if row.currency != currency or row.value is None:
            skipped += 1
            continue

        kept.append(row)

    return kept, skipped


def by_symbol(
    rows: Iterable[HoldingRow],
    classes: dict[str, str],
    tracks: dict[str, str],
    ratios: dict[str, float],
) -> list[Holding]:
    """
    Every symbol once, with its value summed across every account.

    The brief folds a position per account; this folds across them, which is
    the view no broker can give: VTI at Schwab and VTI in a 529 are one fund.
    :param rows: The positions, already filtered to one currency and to a value
    :param classes: Symbol to asset class
    :param tracks: Symbol to the index it follows
    :param ratios: Symbol to expense ratio, in percent
    :return: One entry per symbol, largest first
    :rtype: list[Holding]
    """

    values: dict[GroupKey, float] = {}

    # Keyed on identity, not on the display name: two accounts can share a
    # name -- an alias can give them one on purpose -- and deduplicating by it
    # would report a fund held in both as held in one.
    accounts: dict[GroupKey, dict[tuple[str, str], str]] = {}

    for row in rows:
        # A position with no symbol is grouped only with its own account's.
        # Two unidentified positions at two brokers are not known to be one
        # fund, and summing them would invent both a larger holding and a
        # "held in two accounts" that nobody can verify.
        group: GroupKey = row.symbol or (row.broker, row.account_key)
        values[group] = values.get(group, 0.0) + (row.value or 0.0)
        accounts.setdefault(group, {}).setdefault(
            (row.broker, row.account_key), row.account
        )

    return sorted(
        (
            Holding(
                symbol=group if isinstance(group, str) else NO_SYMBOL,
                value=value,
                accounts=tuple(accounts[group].values()),
                asset_class=(
                    classes.get(group, UNCLASSIFIED)
                    if isinstance(group, str)
                    else UNCLASSIFIED
                ),
                tracks=tracks.get(group) if isinstance(group, str) else None,
                ratio=ratios.get(group) if isinstance(group, str) else None,
            )
            for group, value in values.items()
        ),
        key=lambda held: (-held.value, held.symbol),
    )


def overlaps(holdings: Iterable[Holding], invested: float) -> list[Overlap]:
    """
    The indexes held under more than one symbol.

    One symbol on its own is not an overlap, however many accounts hold it --
    that is the spread, reported apart. Two symbols sharing an index are,
    because every source reports them as unrelated funds.
    :param holdings: Every symbol, from ``by_symbol``
    :param invested: What every position is worth, for the share
    :return: One entry per shared index, largest first
    :rtype: list[Overlap]
    """

    groups: dict[str, list[Holding]] = {}

    for held in holdings:
        if held.tracks is not None:
            groups.setdefault(held.tracks, []).append(held)

    found: list[Overlap] = []

    for index, members in groups.items():
        if len(members) < 2:
            continue

        value: float = sum(held.value for held in members)
        priced: list[Holding] = [held for held in members if held.ratio is not None]
        cheapest: Holding | None = min(
            priced, key=lambda held: held.ratio or 0.0, default=None
        )

        found.append(
            Overlap(
                index=index,
                holdings=tuple(members),
                value=value,
                share=value / invested if invested else 0.0,
                cheapest=cheapest,
                fee=sum(held.annual_fee or 0.0 for held in priced),
                at_cheapest=(
                    0.0
                    if cheapest is None
                    else sum(held.value for held in priced)
                    * (cheapest.ratio or 0.0)
                    / 100
                ),
            )
        )

    return sorted(found, key=lambda overlap: (-overlap.value, overlap.index))


def build_audit(
    portfolio: Portfolio,
    classes: dict[str, str],
    targets: dict[str, float],
    tracks: dict[str, str],
    ratios: dict[str, float],
    threshold: float,
    band: float,
    currency: str = "USD",
) -> Audit:
    """
    Audit what the workspace holds against what the operator declared.
    :param portfolio: What the workspace holds
    :param classes: Symbol to asset class, ``[ALLOCATION] asset_classes``
    :param targets: Class to percentage, ``[ALLOCATION] targets``
    :param tracks: Symbol to index, ``[ALLOCATION] tracks``
    :param ratios: Symbol to expense ratio, ``[FEES] expense_ratios``
    :param threshold: The ratio above which a fund is named, ``[FEES] flag_above``
    :param band: How far a class may drift before it is marked
    :param currency: The one currency to audit
    :return: The findings
    :rtype: Audit
    """

    rows, skipped = _held(rows=portfolio.holdings, currency=currency)
    holdings: list[Holding] = by_symbol(
        rows=rows, classes=classes, tracks=tracks, ratios=ratios
    )
    invested: float = sum(held.value for held in holdings)
    # Accounts holding a summable position, counted by identity for the
    # reason by_symbol keys on it.
    identities: set[tuple[str, str]] = {(row.broker, row.account_key) for row in rows}
    positioned: set[tuple[str, str]] = {
        (row.broker, row.account_key) for row in portfolio.holdings
    }
    unbroken: list[float] = [
        row.value
        for row in portfolio.accounts
        if row.currency == currency
        and row.value
        and (row.broker, row.account_key) not in positioned
    ]
    priced: list[Holding] = [held for held in holdings if held.ratio is not None]

    return Audit(
        invested=invested,
        currency=currency,
        total=portfolio.total(currency=currency),
        account_count=len(identities),
        complete=(
            not any(
                row.value is None
                for row in portfolio.accounts
                if row.currency == currency
            )
            and not any(
                row.value is None
                for row in portfolio.holdings
                if row.currency == currency
            )
        ),
        balance_only=len(unbroken),
        balance_only_value=sum(unbroken),
        holdings=tuple(holdings),
        # No baseline: the audit is a snapshot, and the drift it reports is
        # against the targets rather than against an earlier morning.
        mix=tuple(
            allocation_breakdown(
                rows=rows, classes=classes, baseline={}, targets=targets
            )
        ),
        band=band,
        spread=tuple(held for held in holdings if len(held.accounts) > 1),
        overlaps=tuple(overlaps(holdings=holdings, invested=invested)),
        flagged=tuple(
            sorted(
                (
                    held
                    for held in priced
                    if held.ratio is not None and held.ratio > threshold
                ),
                key=lambda held: -(held.annual_fee or 0.0),
            )
        ),
        threshold=threshold,
        unpriced=tuple(held for held in holdings if held.ratio is None),
        fee=sum(held.annual_fee or 0.0 for held in priced),
        fee_value=sum(held.value for held in priced),
        skipped=skipped,
        target_sum=sum(targets.values()) if targets else None,
        unreadable=tuple(f"{name} ({reason})" for name, reason in portfolio.unreadable),
    )


def _money(amount: float) -> str:
    """
    Dollars, to the cent, with separators.
    :param amount: The figure
    :return: It, formatted
    :rtype: str
    """

    return f"${amount:,.2f}"


def _pct(share: float) -> str:
    """
    A share of one, as a percentage to a tenth.
    :param share: The share, 0 to 1
    :return: It, formatted
    :rtype: str
    """

    return f"{share * 100:.1f}%"


def _mix_lines(audit: Audit) -> list[str]:
    """
    The asset-class table, the drift and the largest holdings.
    :param audit: The findings
    :return: Lines to print
    :rtype: list[str]
    """

    lines: list[str] = [
        (
            f"[*] Mix: {_money(audit.invested)} invested in "
            f"{len(audit.holdings)} funds across {audit.account_count} accounts"
        )
    ]

    # Every share below is of what is invested, and the cash beside it is
    # named rather than folded in: a share over the account total would read
    # as an underweight in every class the more cash was waiting, and a share
    # over the positions alone that never mentioned the cash would add to 100%
    # of a figure that is not the portfolio. The brief's value tile makes the
    # same distinction, in the same words.
    gap: float = audit.total - audit.invested

    if abs(gap) >= CENT and not audit.complete:
        # Not called cash or debt: an account or a position with no stated
        # value moves this gap by exactly its missing amount, and naming the
        # result "borrowed" would be a claim about money nobody measured.
        lines.append(
            f"[-] The accounts report {_money(audit.total)} against "
            f"{_money(audit.invested)} in positions, and some values are "
            "missing, so the difference is not broken down. The shares "
            "below are of what is invested."
        )

    elif gap >= CENT:
        lines.append(
            f"[*] Plus {_money(gap)} in the accounts and in no position; "
            "the shares below are of what is invested."
        )

    elif gap <= -CENT:
        lines.append(
            f"[*] Less {_money(-gap)} borrowed against the positions; "
            "the shares below are of what is invested."
        )

    if not audit.mix:
        lines.append(
            "[-] No asset classes declared; set [ALLOCATION] asset_classes "
            "to see the mix by class."
        )

    for entry in audit.mix:
        aimed: str = ""

        if entry.target is not None and entry.off is not None:
            marker: str = " <- outside the band" if abs(entry.off) > audit.band else ""
            aimed = f"  target {entry.target:g}%, {entry.off:+.1f} points{marker}"

        lines.append(
            f"    {entry.label:<24} {_money(entry.value):>14}  "
            f"{_pct(entry.share):>6}{aimed}"
        )

    if audit.target_sum is not None and abs(audit.target_sum - 100) > TARGET_SLACK:
        lines.append(
            f"[-] [ALLOCATION] targets add up to {audit.target_sum:g}%, not 100%."
        )

    unclassified: list[Holding] = [
        held
        for held in audit.holdings
        if held.asset_class == UNCLASSIFIED and held.symbol != NO_SYMBOL
    ]

    # Whether or not any class is declared. With none, this is every symbol,
    # which is the list somebody setting the table up needs; the largest-funds
    # list below stops at five and would leave the rest unnamed.
    if unclassified:
        lines.append(
            "[-] Not in [ALLOCATION] asset_classes: "
            + ", ".join(held.symbol for held in unclassified)
        )

    lines.append(f"[*] Largest {min(TOP_HOLDINGS, len(audit.holdings))} funds")

    for held in audit.holdings[:TOP_HOLDINGS]:
        share: float = held.value / audit.invested if audit.invested else 0.0
        lines.append(
            f"    {held.symbol:<12} {_money(held.value):>14}  {_pct(share):>6}  "
            f"in {len(held.accounts)} account{'s' if len(held.accounts) != 1 else ''}"
        )

    return lines


def _overlap_lines(audit: Audit) -> list[str]:
    """
    The same fund in several accounts, and one index under several symbols.
    :param audit: The findings
    :return: Lines to print
    :rtype: list[str]
    """

    lines: list[str] = [
        (
            f"[*] Overlap: {len(audit.overlaps)} index"
            f"{'es' if len(audit.overlaps) != 1 else ''} held under more than "
            "one symbol"
        )
    ]

    if not any(held.tracks for held in audit.holdings):
        lines.append(
            "[-] No index declared; set [ALLOCATION] tracks to find one "
            "market held under several tickers."
        )

    for overlap in audit.overlaps:
        lines.append(
            f"    {overlap.index}: {_money(overlap.value)}, {_pct(overlap.share)} "
            "of what is invested, as "
            + ", ".join(
                f"{held.symbol} ({'?' if held.ratio is None else f'{held.ratio:g}%'})"
                for held in overlap.holdings
            )
        )

        if overlap.cheapest is not None and overlap.fee > overlap.at_cheapest:
            lines.append(
                f"      {_money(overlap.fee)}/yr in fees; "
                f"{_money(overlap.at_cheapest)}/yr at {overlap.cheapest.symbol}'s "
                f"{overlap.cheapest.ratio:g}%"
            )

    lines.extend(
        f"    {held.symbol} is held in: {', '.join(held.accounts)}"
        for held in audit.spread
    )

    return lines


def _fee_lines(audit: Audit) -> list[str]:
    """
    The weighted ratio, the funds above the threshold and the funds unpriced.
    :param audit: The findings
    :return: Lines to print
    :rtype: list[str]
    """

    ratio: float | None = audit.fee_ratio

    if ratio is None:
        lines: list[str] = [
            "[-] Fees: no fund has a stated ratio; set [FEES] expense_ratios."
        ]

    else:
        covered: float = audit.fee_value / audit.invested if audit.invested else 0.0
        lines = [
            (
                f"[*] Fees: {_money(audit.fee)}/yr, {ratio:.3f}% weighted, over "
                f"{_pct(covered)} of what is invested"
            )
        ]

    lines.append(
        f"[{'-' if audit.flagged else '+'}] {len(audit.flagged)} fund"
        f"{'s' if len(audit.flagged) != 1 else ''} above "
        f"{audit.threshold:g}% ([FEES] flag_above)"
    )

    for held in audit.flagged:
        lines.append(
            f"    {held.symbol:<12} {held.ratio:g}%  "
            f"{_money(held.annual_fee or 0.0)}/yr on {_money(held.value)}"
        )

    if audit.unpriced:
        lines.append(
            f"[-] No stated ratio, so not in the figure above: "
            f"{_money(sum(held.value for held in audit.unpriced))} in "
            + ", ".join(held.symbol for held in audit.unpriced)
        )

    return lines


def _empty_line(audit: Audit) -> str:
    """
    Why there is nothing to audit, as far as the audit itself can tell.

    "Run a broker first" only when nothing at all came back. An account that
    reports a balance and no positions -- a pre-aggregated 529 -- has run, and
    running it again will not produce a breakdown it never gives.
    :param audit: The findings, with no holdings
    :return: The line
    :rtype: str
    """

    if audit.balance_only:
        return (
            f"[-] No positions to audit: {audit.balance_only} account"
            f"{'s' if audit.balance_only != 1 else ''} report "
            f"{_money(audit.balance_only_value)} with no breakdown into funds."
        )

    if audit.skipped or audit.unreadable:
        return f"[-] No positions to audit in {audit.currency}."

    return "[-] No positions to audit; run a broker first."


def report(audit: Audit) -> list[str]:
    """
    The audit as the lines ``stonksmithdb audit`` prints.
    :param audit: The findings
    :return: Lines, each with the shell's usual "[*]", "[+]" or "[-]" prefix
    :rtype: list[str]
    """

    # Not an early return: the lines after this block are the reason there is
    # nothing to audit -- a broker that would not open, or every position in
    # another currency -- and an empty workspace that hid them would tell the
    # operator to run a broker that already ran.
    lines: list[str] = (
        [*_mix_lines(audit), *_overlap_lines(audit), *_fee_lines(audit)]
        if audit.holdings
        else [_empty_line(audit)]
    )

    if audit.skipped:
        lines.append(
            f"[-] {audit.skipped} position{'s' if audit.skipped != 1 else ''} "
            f"left out: no value, or not in {audit.currency}."
        )

    lines.extend(
        f"[-] {label} could not be read; every figure above is short by it."
        for label in audit.unreadable
    )

    return lines


def run(portfolio: Portfolio) -> tuple[list[str], bool]:
    """
    Audit the workspace against the operator's own settings.

    Fails only where the figures are wrong, not where they are unwelcome: a
    broker that would not open leaves every share short by its money, so the
    command exits non-zero, as ``stale`` and ``brief`` do. A fund above the
    threshold or a class outside its band is a finding, and exits zero -- an
    audit that failed on every finding would fail every day for a 401k with
    one dear fund and nothing cheaper on its menu.
    :param portfolio: What the workspace holds
    :return: (lines to print, ending with any setting that did not parse;
        whether the run should exit non-zero)
    :rtype: tuple[list[str], bool]
    """

    from stonksmith.etc.config import (
        get_allocation_targets,
        get_asset_classes,
        get_drift_band,
        get_expense_ratios,
        get_fee_flag,
        get_index_tracking,
    )

    # Both halves of each pair: the refusals are returned, not raised, and a
    # caller unpacking only the first would drop the report of what the
    # operator mistyped -- which here would surface only as a fee figure
    # covering one fund fewer.
    ratios, bad_ratios = get_expense_ratios()
    targets, bad_targets = get_allocation_targets()

    audit: Audit = build_audit(
        portfolio=portfolio,
        classes=get_asset_classes(),
        targets=targets,
        tracks=get_index_tracking(),
        ratios=ratios,
        threshold=get_fee_flag(),
        band=get_drift_band(),
    )
    lines: list[str] = report(audit)

    lines.extend(
        f"[-] Unreadable [FEES] expense_ratios line, skipped: {line}"
        for line in bad_ratios
    )
    lines.extend(
        f"[-] Unreadable [ALLOCATION] targets line, skipped: {line}"
        for line in bad_targets
    )

    return lines, bool(audit.unreadable)
