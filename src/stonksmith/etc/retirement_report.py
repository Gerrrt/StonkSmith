# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""
retirement_report.py: What `stonksmithdb retirement` prints.

The impure half of helpers.retirement. This reads [RETIREMENT] and [TSP] from
config, the cached DFAS pay pages from ~/.stonksmith, and the newest balance of
every account from the workspace, then hands numbers to the pure functions and
turns what comes back into lines.

**It never fetches.** The pay pages are the ones the TSP broker already caches
when it accrues contributions; a missing one is reported with the command that
caches it. A projection that reached dfas.mil on its own would be a second
network path to keep working for a number that changes once a year.

Every line says what it assumed. A projection is a guess with arithmetic under
it, and the arithmetic is only worth showing if a reader can see which inputs
to argue with.
"""

import dataclasses
import datetime as dt
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from stonksmith.etc.cashflow import CashFlow, Summary, trailing
from stonksmith.etc.config import (
    RetirementSettings,
    get_config,
    get_retirement,
    get_tsp_basd,
    get_tsp_contribution_day,
    get_tsp_contributions,
    get_tsp_rank,
)
from stonksmith.etc.paths import stonksmith_path
from stonksmith.etc.portfolio import Portfolio, account_label
from stonksmith.helpers.dfas import (
    alignment_faults,
    basic_pay_table,
    effective_date,
    monthly_basic_pay,
    normalize_grade,
    table_for,
)
from stonksmith.helpers.retirement import (
    HIGH_THREE_MONTHS,
    MedicalPension,
    Odds,
    Pension,
    Promotion,
    add_months,
    completed_months,
    grade_on,
    grown,
    medical_pension,
    project_balance,
    project_pension,
    shortfall,
    simulate,
)
from stonksmith.helpers.schedule import posting_dates

#: The withdrawal rate the summary line uses to put a portfolio in the same
#: units as a pension. A rule of thumb, labelled as one wherever it is printed.
WITHDRAWAL_PERCENT = 4.0

#: Full months of cash flow ``monthly_contribution = measured`` stands on.
#: Fewer is a season rather than a habit: one month with a bonus in it, or one
#: with a car repair, would set thirty years of deposits.
MEASURED_MIN_MONTHS = 6

#: How to get a pay page cached. The TSP broker stops before fetching one
#: unless its fund and both contribution percentages are set, so naming only
#: rank and basd sends the operator round a loop.
CACHE_COMMAND = (
    "`stonksmith tsp -M tsp` with [TSP] fund, rank, basd, member_contribution "
    "and agency_contribution set (0 for a percentage you do not contribute)"
)

SETUP_HINT = (
    "Add a [RETIREMENT] section to ~/.stonksmith/stonksmith.conf with at least "
    "retire_on = YYYY-MM-DD, and set [TSP] rank and basd. The stonksmith.conf "
    "template describes every key."
)


@dataclass
class Report:
    """Lines to print, and whether the run should exit non-zero."""

    lines: list[str] = field(default_factory=list)
    failed: bool = False

    def say(self, mark: str, text: str) -> None:
        """
        Add one line.
        :param mark: "+", "-", "*" or "!", the prefix every shell command uses
        :param text: The line
        """

        self.lines.append(f"[{mark}] {text}")

    def fail(self, text: str) -> None:
        """
        Add a failure line and mark the report failed.
        :param text: The line
        """

        self.say(mark="-", text=text)
        self.failed = True


@dataclass(frozen=True)
class Career:
    """The [TSP] and [RETIREMENT] facts the pension needs, checked."""

    grade: str
    basd: dt.date
    retire_on: dt.date
    promotions: list[Promotion]
    #: The medical retirement date, when [RETIREMENT] asks for that scenario.
    medical_on: dt.date | None = None

    @property
    def medical(self) -> Career | None:
        """The same career ending on the medical date instead, if there is one."""

        if self.medical_on is None:
            return None

        return dataclasses.replace(self, retire_on=self.medical_on, medical_on=None)

    @property
    def last_day(self) -> dt.date:
        """The later of the two retirement dates: how far pay must be priced."""

        return max(self.retire_on, self.medical_on or self.retire_on)


def newest_cached_table(key: str, root: Path = stonksmith_path) -> Path | None:
    """
    The most recent pay page the TSP broker cached for one grade family.
    :param key: A helpers.dfas.TABLE_PATHS key, such as "WO"
    :param root: Where the cache lives, for tests
    :return: The file, or None when none is cached
    :rtype: Path | None
    """

    found: list[Path] = sorted(root.glob(f"dfas-basic-pay-{key}-*.html"))
    return found[-1] if found else None


def read_career(settings: RetirementSettings, report: Report) -> Career | None:
    """
    Check the grades and dates, saying what is wrong with each.
    :param settings: What [RETIREMENT] said
    :param report: Where problems go
    :return: The career, or None when it cannot be projected
    :rtype: Career | None
    """

    grade: str | None = normalize_grade(rank=get_tsp_rank())

    try:
        basd: dt.date | None = dt.date.fromisoformat(get_tsp_basd())

    except ValueError:
        basd = None

    if grade is None or basd is None:
        report.fail(f"[TSP] rank and basd must both be set. {SETUP_HINT}")
        return None

    promotions: list[Promotion] = []

    for written, effective in settings.promotions:
        canonical: str | None = normalize_grade(rank=written)

        if canonical is None:
            report.fail(f"Promotion grade {written!r} is not a pay grade.")
            continue

        promotions.append(
            Promotion(grade=canonical, effective=dt.date.fromisoformat(effective))
        )

    return Career(
        grade=grade,
        basd=basd,
        retire_on=dt.date.fromisoformat(settings.retire_on),
        promotions=promotions,
        medical_on=(
            dt.date.fromisoformat(settings.medical_retire_on)
            if settings.disability_percent is not None
            else None
        ),
    )


@dataclass(frozen=True)
class PayTable:
    """One grade family's parsed page and the year its rates took effect."""

    rates: dict[str, dict[str, float]]
    year: int


def read_table(key: str, report: Report, root: Path) -> PayTable | None:
    """
    One cached page, refused unless it is a pay table that lines up.

    The TSP broker caches what it fetched before checking it, so the cache can
    hold an error page or one whose columns shifted. The first would price a
    pension at nothing; the second at a real rate for the wrong years of
    service, which is the more dangerous of the two because it looks right.
    :param key: A helpers.dfas.TABLE_PATHS key, such as "WO"
    :param report: Where problems go
    :param root: Where the cache lives
    :return: The table, or None when it cannot be used
    :rtype: PayTable | None
    """

    cached: Path | None = newest_cached_table(key=key, root=root)

    if cached is None:
        report.fail(
            f"No cached DFAS {key} pay table. Run {CACHE_COMMAND} once, "
            "which caches it."
        )
        return None

    try:
        html: str = cached.read_text(encoding="utf-8")

    except (OSError, UnicodeDecodeError) as error:
        report.fail(
            f"{cached.name} could not be read ({error}). Delete it and run "
            f"{CACHE_COMMAND} to cache a fresh copy."
        )
        return None

    rates: dict[str, dict[str, float]] = basic_pay_table(html=html)
    faults: list[str] = alignment_faults(html=html)
    took_effect: dt.date | None = effective_date(html=html)

    if not rates or faults or took_effect is None:
        why: str = (
            "parsed to no rates"
            if not rates
            else f"does not line up ({'; '.join(faults)})"
            if faults
            else "states no effective date, so its raises cannot be counted"
        )
        report.fail(
            f"{cached.name} {why}. Delete it and run {CACHE_COMMAND} to cache "
            "a fresh copy."
        )
        return None

    return PayTable(rates=rates, year=took_effect.year)


def load_tables(
    career: Career, report: Report, root: Path = stonksmith_path
) -> dict[str, PayTable] | None:
    """
    The pay page for every grade family held before retirement.

    A promotion effective on or after the last retirement date projected is
    never priced, so it does not make a family's table required.
    :param career: The checked career
    :param report: Where problems go
    :param root: Where the cache lives, for tests
    :return: Tables keyed by family, or None when any is missing or unusable
    :rtype: dict[str, PayTable] | None
    """

    grades: set[str] = {career.grade} | {
        step.grade for step in career.promotions if step.effective < career.last_day
    }
    tables: dict[str, PayTable] = {}

    for key in sorted({table_for(rank=grade) or "" for grade in grades}):
        table: PayTable | None = read_table(key=key, report=report, root=root)

        if table is None:
            return None

        tables[key] = table

    return tables


def pricer(
    career: Career, tables: dict[str, PayTable], raise_percent: float
) -> tuple[Callable[[str, dt.date], float | None], int]:
    """
    A pay lookup that every family can be grown from one base year with.

    Families can be cached in different years. Growing all of them from the
    oldest would give a newer table raises it already contains, so each rate
    is discounted back to the base year first; growing it forward again then
    lands on exactly its own table year's rate times its own raises.
    :param career: The checked career
    :param tables: The loaded tables
    :param raise_percent: The assumed annual raise
    :return: (grade and day to a base-year rate, the base year)
    :rtype: tuple[Callable[[str, dt.date], float | None], int]
    """

    base: int = min(table.year for table in tables.values())

    def pay_for(grade: str, day: dt.date) -> float | None:
        table: PayTable | None = tables.get(table_for(rank=grade) or "")

        if table is None:
            return None

        rate: float | None = monthly_basic_pay(
            table=table.rates, grade=grade, basd=career.basd, day=day
        )
        growth: float = (1 + raise_percent / 100) ** (table.year - base)
        return rate / growth if rate is not None else None

    return pay_for, base


def tsp_percent(report: Report) -> float | None:
    """
    Member plus agency contribution, in percent of basic pay.

    get_tsp_contributions() answers None for unset and for unreadable alike,
    so the raw text decides which: unset is a real zero, unreadable is a typo
    that must not read as "contributed nothing".
    :param report: Where problems go
    :return: The combined percentage, or None when either is unusable
    :rtype: float | None
    """

    total: float = 0.0

    for option, value in zip(
        ("member_contribution", "agency_contribution"),
        get_tsp_contributions(),
        strict=True,
    ):
        written: str = get_config().get(section="TSP", option=option, fallback="")

        if not written.strip():
            continue

        if value is None or not (math.isfinite(value) and 0 <= value <= 100):
            report.fail(f"[TSP] {option} {written.strip()!r} is not a percentage.")
            return None

        total += value

    return total


def retirement_portfolio(
    portfolio: Portfolio, excluded: tuple[str, ...], report: Report
) -> float:
    """
    Today's balance of the accounts that are the operator's own.

    An account with a beneficiary is someone else's money in every sense that
    matters here -- a 529 pays for a child's school, not a retirement -- so it
    is left out without having to be listed, and said. Anything the total
    cannot honestly include fails the run instead of counting as zero.
    :param portfolio: The workspace as read
    :param excluded: Labels [RETIREMENT] exclude_accounts names
    :param report: Where the exclusions are reported
    :return: The total
    :rtype: float
    """

    total: float = 0.0

    for name, reason in portfolio.unreadable:
        report.fail(f"{name} could not be read ({reason}); the total is short.")

    for row in portfolio.accounts:
        label: str = account_label(row=row)

        if row.beneficiary or label in excluded:
            report.say(mark="*", text=f"Left out of the portfolio: {label}")

        elif row.value is None:
            report.fail(f"{label} has no balance recorded; the total is short.")

        elif not math.isfinite(row.value):
            report.fail(f"{label} has a balance of {row.value}, which is not a number.")

        elif row.currency != "USD":
            report.fail(
                f"{label} is in {row.currency}, which cannot be added to dollars "
                "without a rate. List it in [RETIREMENT] exclude_accounts."
            )

        else:
            total += row.value

    labels: set[str] = {account_label(row=row) for row in portfolio.accounts}

    for name in sorted(set(excluded) - labels):
        report.say(mark="!", text=f"exclude_accounts names {name!r}, which is not here")

    return total


@dataclass
class Contributions:
    """Dollars paid in each month from today, and the months pay had no rate."""

    career: Career
    settings: RetirementSettings
    pay_for: Callable[[str, dt.date], float | None]
    table_year: int
    today: dt.date
    percent: float
    #: (year, month) of every posting still to come. A posting on or before
    #: today is already in the balance the projection starts from -- the TSP
    #: accrual counts it up to the run date -- so adding it again would
    #: double it.
    posts: frozenset[tuple[int, int]] = frozenset()
    unpriced: list[dt.date] = field(default_factory=list)

    @classmethod
    def scheduled(cls, retire_on: dt.date, **kwargs) -> Contributions:
        """
        Contributions posting on [TSP] contribution_day, after today and
        before the retirement date.

        posting_dates() is the same schedule the TSP accrual uses, so the two
        agree on whether this month's contribution is already counted.
        :param retire_on: The retirement date
        :param kwargs: The other fields
        :return: The schedule
        :rtype: Contributions
        """

        dates: list[dt.date] = posting_dates(
            start=kwargs["today"],
            end=retire_on - dt.timedelta(days=1),
            day=get_tsp_contribution_day(),
        )
        return cls(posts=frozenset((d.year, d.month) for d in dates), **kwargs)

    def __call__(self, month: int) -> float:
        """
        Contribution for the month that many months from today's.

        Priced at the grade and band of the month being worked; nothing when
        that month's posting is already in the starting balance or falls on or
        after the retirement date.
        :param month: 0 for the current month
        :return: Dollars
        :rtype: float
        """

        day: dt.date = add_months(day=self.today.replace(day=1), months=month)

        if (day.year, day.month) not in self.posts:
            return 0.0

        tsp: float = 0.0

        if self.percent:
            grade: str = grade_on(
                current=self.career.grade, promotions=self.career.promotions, day=day
            )
            rate: float | None = self.pay_for(grade, day)

            if rate is None:
                self.unpriced.append(day)

            else:
                tsp = (
                    grown(
                        pay=rate,
                        table_year=self.table_year,
                        day=day,
                        raise_percent=self.settings.raise_percent,
                    )
                    * self.percent
                    / 100
                )

        return tsp + self.settings.monthly_contribution


def working_months(today: dt.date, retire_on: dt.date) -> int:
    """
    Calendar months from the current one through the last before retirement.

    Counted by calendar month rather than by completed anniversary months:
    from 4 December to 1 June that is December through May, six months, where
    completed months would say five and drop May. A retirement date later in
    its month adds that month too, since a posting can fall before it. Growth
    is applied the same whole-month way, which credits the current month's
    growth in full -- a few days' return, stated in docs/retirement.md rather
    than modelled.
    :param today: The start of the projection
    :param retire_on: The retirement date
    :return: The number of months, never negative
    :rtype: int
    """

    months: int = (retire_on.year - today.year) * 12 + retire_on.month - today.month
    return max(months + (1 if retire_on.day > 1 else 0), 0)


def pay_cuts(
    career: Career,
    pay_for: Callable[[str, dt.date], float | None],
    today: dt.date,
) -> list[str]:
    """
    Grade changes before retirement that lower basic pay.

    High-3 is taken as the final 36 months, which is the highest 36 only while
    pay never falls. Raises are never negative and service bands only climb,
    so the one way it can fall is a change of grade family -- a W-4 taking a
    commission as O-1E is the real case. Such a career is refused rather than
    averaged over its lower months.
    :param career: The checked career
    :param pay_for: (grade, day) to a rate, all on one base year
    :param today: The date the projection starts from
    :return: One description per lowering change
    :rtype: list[str]
    """

    cuts: list[str] = []

    steps: list[Promotion] = sorted(career.promotions, key=lambda step: step.effective)

    for index, step in enumerate(steps):
        if step.effective >= career.retire_on:
            continue

        # The earliest entry dated in the past starts the stated history:
        # nothing says what came before it, and comparing it with today's
        # grade would invent a cut out of a W-2 that later became a W-3.
        if index == 0 and step.effective <= today:
            continue

        before: str = grade_on(
            current=career.grade,
            promotions=career.promotions,
            day=step.effective - dt.timedelta(days=1),
        )
        old: float | None = pay_for(before, step.effective)
        new: float | None = pay_for(step.grade, step.effective)

        if old is not None and new is not None and new < old:
            cuts.append(f"{before} to {step.grade} on {step.effective}")

    return cuts


def describe_history(career: Career, today: dt.date, report: Report) -> None:
    """
    Say when High-3 reaches back before today on a grade nobody stated.

    A month before the earliest listed promotion is priced at today's grade.
    That is right for the future and an assumption for the past: someone
    promoted last year who retires next year has High-3 months they held at
    the lower grade. Listing that earlier grade with its date of rank
    corrects it, so the line says how.
    :param career: The checked career
    :param today: The date the projection starts from
    :param report: Where the line goes
    """

    window: dt.date = add_months(
        day=career.retire_on.replace(day=1), months=-HIGH_THREE_MONTHS
    )

    if window >= today.replace(day=1):
        return

    if any(step.effective <= window for step in career.promotions):
        return

    report.say(
        mark="!",
        text=(
            f"High-3 starts {window:%Y-%m}, before today, and those months are "
            f"priced at {career.grade} unless promotions says otherwise. If you "
            "held a lower grade then, list it under [RETIREMENT] promotions with "
            "its date of rank."
        ),
    )


def covered_through(portfolio: Portfolio, account_key: str) -> dt.date | None:
    """
    The latest date one TSP account's units are known to include.

    Not the account's as-of date, which is the price date: a fresh price can
    sit on a unit count that is months behind, and an old price on one that
    is current. The holdings carry the real answer -- the anchored count's
    units_as_of, and the estimated-contributions row's, which the accrual
    dates to the posting before the first month it could not price, so no
    deposit before it is missing.
    :param portfolio: The workspace as read
    :param account_key: The account asked about
    :return: The newest units_as_of among its holdings, or None when none parses
    :rtype: dt.date | None
    """

    dates: list[dt.date] = []

    for holding in portfolio.holdings:
        # Keys are unique within a broker, not across them, so another
        # broker's holding under the same key says nothing about this count.
        if holding.broker != "tsp" or holding.account_key != account_key:
            continue

        try:
            dates.append(dt.date.fromisoformat((holding.units_as_of or "")[:10]))

        except ValueError:
            continue

    return max(dates) if dates else None


def included_tsp(portfolio: Portfolio, excluded: tuple[str, ...]) -> bool:
    """
    Whether any TSP account is part of the retirement portfolio.

    When none is -- every TSP account excluded, or none in the workspace --
    the TSP's future deposits have nowhere to land, and projecting them
    would bring an account the operator left out back in through its
    contributions.
    :param portfolio: The workspace as read
    :param excluded: Labels [RETIREMENT] exclude_accounts names
    :return: True when at least one TSP account counts
    :rtype: bool
    """

    return any(
        row.broker == "tsp"
        and not row.beneficiary
        and account_label(row=row) not in excluded
        for row in portfolio.accounts
    )


def missed_postings(
    portfolio: Portfolio, excluded: tuple[str, ...], today: dt.date
) -> list[str]:
    """
    TSP balances whose units stop short of a contribution that has posted.

    Contributions are projected from after today, on the reasoning that the
    TSP accrual has counted everything up to the run. That holds only when
    the stored units reach the latest posting: a balance whose count stops
    earlier has those postings in neither the balance nor the projection. So
    such an account is named, and so is one whose coverage cannot be read at
    all -- the fix is a TSP run, not a guess at what it would have added.
    :param portfolio: The workspace as read
    :param excluded: Labels [RETIREMENT] exclude_accounts names
    :param today: The date the projection starts from
    :return: One description per account that is behind or unknown
    :rtype: list[str]
    """

    behind: list[str] = []

    for row in portfolio.accounts:
        label: str = account_label(row=row)

        if row.broker != "tsp" or label in excluded or row.beneficiary:
            continue

        covered: dt.date | None = covered_through(
            portfolio=portfolio, account_key=row.account_key
        )

        if covered is None:
            behind.append(f"{label} records no date its units were true through")
            continue

        missed: list[dt.date] = posting_dates(
            start=covered, end=today, day=get_tsp_contribution_day()
        )

        if missed:
            behind.append(
                f"{label} has units through {covered}, before the {missed[-1]} posting"
            )

    return behind


def describe_pension(pension: Pension, report: Report) -> None:
    """
    Print the pension and what it was built from.
    :param pension: The projection
    :param report: Where the lines go
    """

    plan: str = "BRS" if pension.plan == "brs" else "legacy High-3"
    report.say(
        mark="*",
        text=(
            f"{plan}: {pension.multiplier:g}% x {pension.years_of_service:.2f} "
            f"years x High-3 ${pension.high_three:,.2f}/mo"
        ),
    )

    for month in pension.unpriced:
        report.say(
            mark="!",
            text=f"No published rate for the grade held in {month:%Y-%m}; "
            "left out of High-3 rather than counted as zero.",
        )

    if not pension.eligible:
        report.fail(
            f"{pension.years_of_service:.2f} years is short of the 20 a regular "
            "retirement needs, so there is no pension at that date."
        )
        return

    report.say(
        mark="+",
        text=(
            f"Pension from {pension.retire_on}: ${pension.monthly:,.2f}/mo, "
            f"${pension.monthly * 12:,.2f}/yr (gross, nominal)"
        ),
    )


def describe_unpriced(months: list[dt.date], report: Report) -> None:
    """
    Name the months whose TSP contribution could not be priced.

    The pension's own unpriced months are only the last 36; a gap earlier in
    the career would otherwise shrink the projected savings without a word.
    :param months: The months, in order
    :param report: Where the line goes
    """

    if months:
        report.say(
            mark="!",
            text=(
                f"No published rate for {len(months)} month(s) from "
                f"{months[0]:%Y-%m} to {months[-1]:%Y-%m}; their TSP "
                "contributions are left out of the portfolio."
            ),
        )


def setup(
    report: Report, today: dt.date, root: Path
) -> tuple[RetirementSettings, Career, dict[str, PayTable], float] | None:
    """
    Everything the projection needs before any arithmetic, or None.
    :param report: Where problems go
    :param today: The date the projection starts from
    :param root: Where the pay-table cache lives
    :return: (settings, career, tables, TSP percent), or None
    :rtype: tuple[RetirementSettings, Career, dict[str, PayTable], float] | None
    """

    settings, problems = get_retirement()

    for problem in problems:
        report.say(mark="!", text=f"[RETIREMENT] {problem}")

    if settings is None:
        report.fail(f"No retirement date configured. {SETUP_HINT}")
        return None

    career: Career | None = read_career(settings=settings, report=report)

    if career is None:
        return None

    held: str = grade_on(current=career.grade, promotions=career.promotions, day=today)

    if held != career.grade:
        # The newest promotion dated by today wins over [TSP] rank, so a
        # history that stops one grade short would price every month from
        # here to retirement at the old grade -- High-3 and deposits both
        # understated, with nothing on screen to say why.
        report.fail(
            f"[RETIREMENT] promotions puts you at {held} today, but [TSP] rank "
            f"says {career.grade}. Add a {career.grade} line with its date of "
            "rank, or correct whichever is wrong."
        )
        return None

    for option, day in (
        ("retire_on", career.retire_on),
        ("medical_retire_on", career.medical_on),
    ):
        if day is not None and day <= today:
            report.fail(
                f"{option} {day} is not in the future; this projects forward "
                "from today and cannot rebuild a past portfolio."
            )
            return None

        if day is not None and day <= career.basd:
            report.fail(
                f"{option} {day} is not after [TSP] basd {career.basd}, so there "
                "is no service to retire from."
            )
            return None

    tables = load_tables(career=career, report=report, root=root)
    percent: float | None = tsp_percent(report=report)

    if tables is None or percent is None:
        return None

    return settings, career, tables, percent


@dataclass(frozen=True)
class Pricing:
    """What every scenario is priced with, so each is one call."""

    settings: RetirementSettings
    pay_for: Callable[[str, dt.date], float | None]
    table_year: int
    today: dt.date
    #: Member plus agency TSP percentage, 0 when no TSP account counts.
    percent: float = 0.0

    def pension(self, career: Career) -> Pension:
        """
        The regular pension a career ending on its retire_on would earn.
        :param career: The career, ending when the scenario does
        :return: The projection
        :rtype: Pension
        """

        return project_pension(
            plan=self.settings.plan,
            retire_on=career.retire_on,
            basd=career.basd,
            current_grade=career.grade,
            promotions=career.promotions,
            pay_for=self.pay_for,
            table_year=self.table_year,
            raise_percent=self.settings.raise_percent,
        )

    def deposits(self, career: Career) -> tuple[list[float], list[dt.date]]:
        """
        Every month's deposit from now to a career's retire_on, as a list.

        The same schedule balance() compounds, laid out so the Monte Carlo can
        replay it under other returns.
        :param career: The career, ending when the scenario does
        :return: (dollars per month, months whose TSP deposit could not be priced)
        :rtype: tuple[list[float], list[dt.date]]
        """

        paid = Contributions.scheduled(
            retire_on=career.retire_on,
            career=career,
            settings=self.settings,
            pay_for=self.pay_for,
            table_year=self.table_year,
            today=self.today,
            percent=self.percent,
        )
        months: int = working_months(today=self.today, retire_on=career.retire_on)
        return [paid(month) for month in range(months)], paid.unpriced

    def balance(self, start: float, career: Career) -> tuple[float, list[dt.date]]:
        """
        The portfolio on a career's retire_on, contributing until then.
        :param start: Today's total
        :param career: The career, ending when the scenario does
        :return: (the balance, months whose TSP deposit could not be priced)
        :rtype: tuple[float, list[dt.date]]
        """

        paid = Contributions.scheduled(
            retire_on=career.retire_on,
            career=career,
            settings=self.settings,
            pay_for=self.pay_for,
            table_year=self.table_year,
            today=self.today,
            percent=self.percent,
        )
        balance: float = project_balance(
            start=start,
            months=working_months(today=self.today, retire_on=career.retire_on),
            annual_return=self.settings.return_percent,
            monthly_contribution=paid,
        )
        return balance, paid.unpriced


def describe_odds(
    pension: Pension, start: float, career: Career, pricing: Pricing, report: Report
) -> Odds | None:
    """
    Print the odds the portfolio and pension together fund [RETIREMENT] target_income.

    The pension is the floor. It is paid whatever markets do, so the target is
    first met from it and only the rest -- the shortfall -- is drawn from the
    portfolio. A pension that covers the whole target leaves nothing at risk,
    and the line says so instead of running paths that cannot fail.
    :param pension: The regular projection
    :param start: Today's portfolio total
    :param career: The checked career
    :param pricing: What every scenario is priced with
    :param report: Where the lines go
    :return: What the paths found, or None when no target is set or none ran
    :rtype: Odds | None
    """

    target: float | None = pricing.settings.target_income

    if target is None:
        return None

    return run_odds(
        yearly_pension=pension.monthly * 12 if pension.eligible else 0.0,
        target=target,
        start=start,
        career=career,
        pricing=pricing,
        months=pricing.settings.years_in_retirement * 12,
        report=report,
    )


def run_odds(
    yearly_pension: float,
    target: float,
    start: float,
    career: Career,
    pricing: Pricing,
    months: int,
    report: Report,
    label: str = "",
) -> Odds | None:
    """
    Simulate one scenario against a target and print what the paths found.
    :param yearly_pension: The pension that scenario pays, the floor; 0 for none
    :param target: Yearly spending, in that scenario's retirement-date dollars
    :param start: Today's portfolio total
    :param career: The career, ending when the scenario does
    :param pricing: What every scenario is priced with
    :param months: Months of retirement the gap has to be funded for
    :param report: Where the lines go
    :param label: Prefixes each line, such as "Medical", to tell scenarios apart
    :return: What the paths found, or None when the pension covers the target
    :rtype: Odds | None
    """

    settings: RetirementSettings = pricing.settings
    gap: float = shortfall(target=target, pension=yearly_pension)
    years: str = _years(months)
    lead: str = f"{label}: " if label else ""
    pension_name: str = f"the {label.lower()} pension" if label else "the pension"

    if not gap:
        report.say(
            mark="+",
            text=(
                f"{pension_name[0].upper()}{pension_name[1:]} alone covers the "
                f"${target:,.2f}/yr target from "
                f"{career.retire_on}, so it holds whatever the markets do."
            ),
        )
        return None

    deposits, _ = pricing.deposits(career=career)
    odds: Odds = simulate(
        start=start,
        deposits=deposits,
        annual_return=settings.return_percent,
        volatility=settings.volatility_percent,
        gap=gap,
        inflation=settings.inflation_percent,
        years=settings.years_in_retirement,
        paths=settings.simulations,
        months=months,
    )
    covered: str = (
        f"{pension_name} covers ${yearly_pension:,.2f} of it"
        if yearly_pension
        else "there is no pension at that date"
    )
    report.say(
        mark="*",
        text=(
            f"{lead}Monte Carlo, {odds.paths:,} paths at "
            f"{settings.return_percent:g}%/yr with {settings.volatility_percent:g}% "
            f"volatility: a ${target:,.2f}/yr target from {career.retire_on}; "
            f"{covered}, so the portfolio funds ${gap:,.2f}/yr, rising "
            f"{settings.inflation_percent:g}%/yr for {years} years."
        ),
    )
    margin: str = (
        f" (within {odds.margin * 100:.1f} points from sampling)"
        if 0 < odds.probability < 1
        else ""
    )
    report.say(
        mark="+",
        text=f"{lead}{'o' if label else 'O'}dds the target lasts {years} years: "
        f"{odds.probability:.1%}{margin}",
    )
    report.say(
        mark="*",
        text=(
            f"{lead}{'p' if label else 'P'}ortfolio on {career.retire_on}: "
            f"${odds.percentile(0.1):,.2f} "
            f"at the 10th percentile, ${odds.percentile(0.5):,.2f} median, "
            f"${odds.percentile(0.9):,.2f} at the 90th."
        ),
    )

    if odds.median_failure is not None:
        report.say(
            mark="!",
            text=(
                f"{'Medical: w' if label else 'W'}here it falls short, the "
                f"portfolio runs out after {odds.median_failure:.1f} years at the "
                f"median, and {pension_name} is all that is left."
            ),
        )

    return odds


def _years(months: int) -> str:
    """
    A horizon in years for a line of output: "30", or "33.5" when not whole.
    :param months: The horizon in months
    :return: The years, to a tenth, without a trailing .0
    :rtype: str
    """

    return f"{months / 12:.1f}".removesuffix(".0")


def describe_medical_odds(
    career: Career,
    pension: MedicalPension,
    start: float,
    pricing: Pricing,
    regular: Odds | None,
    report: Report,
) -> None:
    """
    Print the odds for the medical retirement, against the same target and end.

    Two things are held fixed so the comparison is fair. **The target** is the
    regular one, restated in the medical date's dollars: target_income is in
    retire_on dollars, and the gap then rises with inflation, so both paths
    want the same spending in the same year. **The end** is the regular plan's
    -- retire_on plus years_in_retirement -- so a retirement three years sooner
    funds three more years, which is the real cost of starting early and the
    reason the same number of years each would flatter it.

    The markets are the same too: simulate() gives draw k on a path to month k
    from today in both runs, so the two see the same return in the same
    calendar month, and the gap between their odds is the plan, not luck.
    :param career: The checked career, with its medical date
    :param pension: The medical projection
    :param start: Today's portfolio total
    :param pricing: What every scenario is priced with
    :param regular: The regular run's odds, or None when it ran none
    :param report: Where the lines go
    """

    settings: RetirementSettings = pricing.settings
    target: float | None = settings.target_income
    medical: Career | None = career.medical

    if target is None or medical is None:
        return

    # Positive when the medical date is earlier: that many more months to fund.
    sooner: int = working_months(
        today=pricing.today, retire_on=career.retire_on
    ) - working_months(today=pricing.today, retire_on=medical.retire_on)
    months: int = max(settings.years_in_retirement * 12 + sooner, 12)
    restated: float = target / (1 + settings.inflation_percent / 100) ** (sooner / 12)
    report.say(
        mark="*",
        text=(
            f"Medical odds run to the regular plan's end, "
            f"{add_months(career.retire_on, settings.years_in_retirement * 12):%Y-%m}, "
            f"on the same target: ${target:,.2f}/yr in {career.retire_on} dollars "
            f"is ${restated:,.2f}/yr in {medical.retire_on} dollars at "
            f"{settings.inflation_percent:g}% inflation."
        ),
    )
    odds: Odds | None = run_odds(
        yearly_pension=pension.monthly * 12,
        target=restated,
        start=start,
        career=medical,
        pricing=pricing,
        months=months,
        report=report,
        label="Medical",
    )
    medical_probability: float = 1.0 if odds is None else odds.probability
    regular_probability: float = 1.0 if regular is None else regular.probability

    report.say(
        mark="*",
        text=(
            f"Odds against regular: {medical_probability:.1%} medical, "
            f"{regular_probability:.1%} regular, the same markets month for month."
        ),
    )


def describe_medical(
    career: Career,
    regular: Pension,
    start: float,
    pricing: Pricing,
    report: Report,
    regular_odds: Odds | None = None,
) -> None:
    """
    Print the medical retirement beside the regular one.

    The two end on different dates, so each is shown on its own date first,
    and then the medical path is carried to the regular date -- pension
    already drawn, and the portfolio left to grow with nothing more paid in --
    which is the comparison a decision actually turns on.
    :param career: The checked career, with its medical date
    :param regular: The regular projection, to compare against
    :param start: Today's portfolio total
    :param pricing: What every scenario is priced with
    :param report: Where the lines go
    :param regular_odds: The regular run's odds, to print the medical ones against
    """

    medical: Career | None = career.medical
    rating: float | None = pricing.settings.disability_percent

    if medical is None or rating is None:
        return

    describe_history(career=medical, today=pricing.today, report=report)
    pension: MedicalPension = medical_pension(
        longevity=pricing.pension(career=medical),
        rating=rating,
        tdrl=pricing.settings.tdrl,
    )
    on: dt.date = medical.retire_on

    for month in pension.longevity.unpriced:
        report.say(
            mark="!",
            text=f"No published rate for the grade held in {month:%Y-%m}; "
            "left out of the medical High-3 rather than counted as zero.",
        )

    report.say(
        mark="*",
        text=(
            f"Medical retirement on {on}, {rating:g}% DoD rating"
            f"{' on the TDRL' if pension.tdrl else ''}: greater of "
            f"{pension.longevity.multiplier:g}% x "
            f"{pension.longevity.years_of_service:.2f} years "
            f"({pension.service_percent:.2f}%) or the rating capped at 75%. "
            f"{pension.percent:.2f}% of High-3 "
            f"${pension.longevity.high_three:,.2f}/mo, set by {pension.basis}."
        ),
    )

    if not pension.eligible:
        report.fail(
            f"A {rating:g}% rating with {pension.longevity.years_of_service:.2f} "
            "years is separation with severance pay, not retirement: that takes "
            "a 30% rating or 20 years. Severance is not projected."
        )
        return

    balance, unpriced = pricing.balance(start=start, career=medical)

    if on > career.retire_on:
        describe_unpriced(months=unpriced, report=report)

    report.say(
        mark="+",
        text=(
            f"Medical pension from {on}: ${pension.monthly:,.2f}/mo, "
            f"${pension.monthly * 12:,.2f}/yr (gross, nominal, before any VA offset)"
        ),
    )
    report.say(
        mark="+",
        text=(
            f"Medical: portfolio ${balance:,.2f} by {on}; together "
            f"${pension.monthly * 12 + balance * WITHDRAWAL_PERCENT / 100:,.2f}/yr "
            f"at a {WITHDRAWAL_PERCENT:g}% withdrawal"
        ),
    )
    compare(
        regular=regular,
        medical=pension,
        balance=balance,
        pricing=pricing,
        report=report,
    )
    describe_medical_odds(
        career=career,
        pension=pension,
        start=start,
        pricing=pricing,
        regular=regular_odds,
        report=report,
    )


def compare(
    regular: Pension,
    medical: MedicalPension,
    balance: float,
    pricing: Pricing,
    report: Report,
) -> None:
    """
    The difference in pension, and where the medical path stands on the regular date.
    :param regular: The regular projection
    :param medical: The medical projection
    :param balance: The medical path's portfolio on its own date
    :param pricing: What every scenario is priced with
    :param report: Where the lines go
    """

    if regular.eligible:
        gap: float = (medical.monthly - regular.monthly) * 12
        report.say(
            mark="*",
            text=(
                f"Medical against regular: ${abs(gap):,.2f}/yr "
                f"{'more' if gap >= 0 else 'less'} pension, starting "
                f"{_months_apart(medical.longevity.retire_on, regular.retire_on)}."
            ),
        )

    first: dt.date = medical.longevity.retire_on

    if first >= regular.retire_on:
        return

    drawn: float = medical.monthly * completed_months(
        start=first, end=regular.retire_on
    )
    # Both horizons are measured from today. Counting the second from the
    # medical date would count that date's own month twice when it falls
    # after the first.
    grown_on: float = project_balance(
        start=balance,
        months=working_months(today=pricing.today, retire_on=regular.retire_on)
        - working_months(today=pricing.today, retire_on=first),
        annual_return=pricing.settings.return_percent,
        monthly_contribution=lambda month: 0.0,
    )
    report.say(
        mark="*",
        text=(
            f"By {regular.retire_on} the medical path has drawn ${drawn:,.2f} of "
            f"pension, and its portfolio is ${grown_on:,.2f} with nothing paid "
            f"in after {first}."
        ),
    )


def _months_apart(first: dt.date, second: dt.date) -> str:
    """
    How much earlier or later one date is than another, in words.
    :param first: The date described
    :param second: The date it is compared with
    :return: Such as "18 months earlier" or "the same month"
    :rtype: str
    """

    months: int = (second.year - first.year) * 12 + second.month - first.month

    if months == 0:
        return "the same month"

    return f"{abs(months)} months {'earlier' if months > 0 else 'later'}"


def describe_cash_flow(
    settings: RetirementSettings,
    career: Career,
    cashflow: CashFlow | None,
    today: dt.date,
    report: Report,
) -> RetirementSettings | None:
    """
    What Monarch's cash flow says beside the stated figures, and the measured
    contribution when ``monthly_contribution = measured`` asks for it.

    The spending line is there to be held against target_income, which is in
    retirement-date dollars: the two are only comparable once the target is
    brought back to today's, so that is printed too rather than left to the
    reader.
    :param settings: [RETIREMENT]
    :param career: Dates the projection runs between
    :param cashflow: What `stonksmith monarch -M cashflow` stored, or None
    :param today: The date the projection starts from
    :param report: Where the lines go
    :return: The settings to project with, or None when measured was asked
        for and there is too little to measure
    :rtype: RetirementSettings | None
    """

    summary: Summary | None = trailing(cashflow=cashflow) if cashflow else None

    if summary is not None:
        rate: str = (
            f" ({summary.rate * 100:.0f}% of income)"
            if summary.rate is not None
            else ""
        )
        report.say(
            mark="+",
            text=(
                f"Cash flow: {summary.months} full month(s) to {summary.last[:7]} "
                f"in Monarch, spending ${summary.yearly_spending:,.0f}/yr and "
                f"saving ${summary.monthly_saved:,.0f}/mo{rate}"
            ),
        )

        if cashflow is not None and cashflow.saving_groups:
            report.say(
                mark="*",
                text=(
                    f"${summary.saving / summary.months:,.0f}/mo of that saving "
                    "is Monarch spending counted as saving: "
                    f"{', '.join(cashflow.saving_groups)} ([MONARCH] savings_groups)"
                ),
            )

        if settings.target_income is not None:
            years: float = max(0.0, (career.retire_on - today).days / 365.25)
            now: float = settings.target_income / (
                (1 + settings.inflation_percent / 100) ** years
            )
            report.say(
                mark="*",
                text=(
                    f"target_income ${settings.target_income:,.0f} in "
                    f"{career.retire_on} dollars is about ${now:,.0f} today at "
                    f"{settings.inflation_percent:g}% inflation, beside "
                    f"${summary.yearly_spending:,.0f}/yr spent now."
                ),
            )

    if not settings.measured_contribution:
        return settings

    if summary is None or summary.months < MEASURED_MIN_MONTHS:
        held: str = "none is stored" if summary is None else f"{summary.months} are"
        report.fail(
            "monthly_contribution = measured needs at least "
            f"{MEASURED_MIN_MONTHS} full months of Monarch cash flow, and {held}. "
            "Run `stonksmith monarch -M cashflow`, or give a figure."
        )
        return None

    saved: float = max(0.0, summary.monthly_saved)

    if summary.monthly_saved <= 0:
        report.say(
            mark="!",
            text=(
                "monthly_contribution = measured: Monarch shows spending at or "
                "above income, so nothing is added outside the TSP."
            ),
        )

    else:
        report.say(
            mark="+",
            text=(
                f"monthly_contribution: ${saved:,.0f}/mo, measured from Monarch "
                f"({summary.first[:7]} to {summary.last[:7]})"
            ),
        )

    return dataclasses.replace(settings, monthly_contribution=saved)


def build(
    portfolio: Portfolio,
    today: dt.date,
    root: Path = stonksmith_path,
    cashflow: CashFlow | None = None,
) -> Report:
    """
    The whole report.
    :param portfolio: The workspace as read
    :param today: The date the projection starts from
    :param root: Where the pay-table cache lives, for tests
    :param cashflow: Monarch's stored cash flow, or None when none is read
    :return: The lines, and whether the run failed
    :rtype: Report
    """

    report = Report()
    ready = setup(report=report, today=today, root=root)

    if ready is None:
        return report

    settings, career, tables, percent = ready
    measured: RetirementSettings | None = describe_cash_flow(
        settings=settings, career=career, cashflow=cashflow, today=today, report=report
    )

    if measured is None:
        return report

    settings = measured
    pay_for, table_year = pricer(
        career=career, tables=tables, raise_percent=settings.raise_percent
    )
    pricing = Pricing(
        settings=settings, pay_for=pay_for, table_year=table_year, today=today
    )
    pension: Pension = pricing.pension(career=career)
    # Checked through the later of the two dates: a cut before a medical
    # retirement that comes after the regular one breaks that High-3 too.
    cuts: list[str] = pay_cuts(
        career=dataclasses.replace(career, retire_on=career.last_day),
        pay_for=pay_for,
        today=today,
    )

    if cuts:
        report.fail(
            f"Basic pay falls at {', '.join(cuts)}. High-3 here is the last 36 "
            "months, which is only the highest 36 while pay never falls, so this "
            "career is not projected rather than understated."
        )
        return report

    describe_history(career=career, today=today, report=report)
    describe_pension(pension=pension, report=report)

    start: float = retirement_portfolio(
        portfolio=portfolio, excluded=settings.exclude_accounts, report=report
    )

    if percent and not included_tsp(
        portfolio=portfolio, excluded=settings.exclude_accounts
    ):
        report.say(
            mark="*",
            text="No TSP account is in the portfolio, so its future "
            "contributions are left out too.",
        )
        percent = 0.0

    behind_tsp: list[str] = (
        missed_postings(
            portfolio=portfolio, excluded=settings.exclude_accounts, today=today
        )
        if percent
        else []
    )

    for behind in behind_tsp:
        report.fail(
            f"{behind}, so contributions since are in neither the balance nor "
            "the projection. Run `stonksmith tsp -M tsp` to bring it current."
        )

    pricing = dataclasses.replace(pricing, percent=percent)
    balance, unpriced = pricing.balance(start=start, career=career)
    describe_unpriced(months=unpriced, report=report)
    drawn: float = balance * WITHDRAWAL_PERCENT / 100

    report.say(
        mark="+",
        text=(
            f"Portfolio: ${start:,.2f} today, ${balance:,.2f} by "
            f"{career.retire_on} at {settings.return_percent:g}%/yr"
        ),
    )
    report.say(
        mark="+",
        text=(
            f"Together: ${pension.monthly * 12 + drawn:,.2f}/yr, counting the "
            f"portfolio at a {WITHDRAWAL_PERCENT:g}% withdrawal (a rule of thumb)"
            if pension.eligible
            else f"Portfolio at a {WITHDRAWAL_PERCENT:g}% withdrawal: "
            f"${drawn:,.2f}/yr (a rule of thumb)"
        ),
    )
    odds: Odds | None = describe_odds(
        pension=pension, start=start, career=career, pricing=pricing, report=report
    )
    describe_medical(
        career=career,
        regular=pension,
        start=start,
        pricing=pricing,
        report=report,
        regular_odds=odds,
    )
    report.say(
        mark="*",
        text=(
            f"Assumes {settings.raise_percent:g}%/yr pay raises from each "
            "cached table's year; nominal dollars, before tax."
        ),
    )

    return report
