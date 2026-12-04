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

import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from stonksmith.etc.config import (
    RetirementSettings,
    get_retirement,
    get_tsp_basd,
    get_tsp_contributions,
    get_tsp_rank,
)
from stonksmith.etc.paths import stonksmith_path
from stonksmith.etc.portfolio import Portfolio, account_label
from stonksmith.helpers.dfas import (
    basic_pay_table,
    effective_date,
    monthly_basic_pay,
    normalize_grade,
    table_for,
)
from stonksmith.helpers.retirement import (
    Pension,
    Promotion,
    add_months,
    completed_months,
    grade_on,
    grown,
    project_balance,
    project_pension,
)

#: The withdrawal rate the summary line uses to put a portfolio in the same
#: units as a pension. A rule of thumb, labelled as one wherever it is printed.
WITHDRAWAL_PERCENT = 4.0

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
    )


def load_tables(
    career: Career, report: Report, root: Path = stonksmith_path
) -> tuple[dict[str, dict[str, dict[str, float]]], int] | None:
    """
    The pay page for every grade family the career passes through.
    :param career: The checked career
    :param report: Where problems go
    :param root: Where the cache lives, for tests
    :return: (tables keyed by family, the year they took effect), or None
    :rtype: tuple[dict[str, dict[str, dict[str, float]]], int] | None
    """

    grades: set[str] = {career.grade, *(step.grade for step in career.promotions)}
    tables: dict[str, dict[str, dict[str, float]]] = {}
    years: set[int] = set()

    for key in sorted({table_for(rank=grade) or "" for grade in grades}):
        cached: Path | None = newest_cached_table(key=key, root=root)

        if cached is None:
            report.fail(
                f"No cached DFAS {key} pay table. Run `stonksmith tsp -M tsp` "
                "once with [TSP] rank and basd set, which caches it."
            )
            return None

        html: str = cached.read_text(encoding="utf-8")
        tables[key] = basic_pay_table(html=html)
        took_effect: dt.date | None = effective_date(html=html)
        years.add(took_effect.year if took_effect else dt.date.today().year)

    return tables, min(years)


def retirement_portfolio(
    portfolio: Portfolio, excluded: tuple[str, ...], report: Report
) -> float:
    """
    Today's balance of the accounts that are the operator's own.

    An account with a beneficiary is someone else's money in every sense that
    matters here -- a 529 pays for a child's school, not a retirement -- so it
    is left out without having to be listed, and said.
    :param portfolio: The workspace as read
    :param excluded: Labels [RETIREMENT] exclude_accounts names
    :param report: Where the exclusions are reported
    :return: The total
    :rtype: float
    """

    total: float = 0.0

    for name, reason in portfolio.unreadable:
        # A database that will not open is money the total cannot see, and a
        # projection built on a short total is short by the same amount
        # compounded for years.
        report.fail(f"{name} could not be read ({reason}); the total is short.")

    for row in portfolio.accounts:
        label: str = account_label(row=row)

        if row.beneficiary or label in excluded:
            report.say(mark="*", text=f"Left out of the portfolio: {label}")
            continue

        total += row.value or 0.0

    for name in sorted(
        set(excluded) - {account_label(row=r) for r in portfolio.accounts}
    ):
        report.say(mark="!", text=f"exclude_accounts names {name!r}, which is not here")

    return total


def contribution_for(
    career: Career,
    settings: RetirementSettings,
    pay_for: Callable[[str, dt.date], float | None],
    table_year: int,
    today: dt.date,
) -> Callable[[int], float]:
    """
    Dollars paid in during month n from today: TSP percentages of projected
    basic pay, where [TSP] states them, plus any flat monthly amount.
    :param career: The checked career
    :param settings: What [RETIREMENT] said
    :param pay_for: (grade, day) to the current table's rate
    :param table_year: The year that table took effect
    :param today: The start of the projection
    :return: Month index to dollars
    :rtype: Callable[[int], float]
    """

    member, agency = get_tsp_contributions()
    percent: float = (member or 0.0) + (agency or 0.0)

    def paid(month: int) -> float:
        # Pay for a month lands at its end, so month 0's is priced on the
        # first of next month -- the same instant project_balance adds it.
        day: dt.date = add_months(day=today.replace(day=1), months=month + 1)
        grade: str = grade_on(
            current=career.grade, promotions=career.promotions, day=day
        )
        rate: float | None = pay_for(grade, day)
        tsp: float = (
            grown(
                pay=rate,
                table_year=table_year,
                day=day,
                raise_percent=settings.raise_percent,
            )
            * percent
            / 100
            if rate
            else 0.0
        )
        return tsp + settings.monthly_contribution

    return paid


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


def build(portfolio: Portfolio, today: dt.date, root: Path = stonksmith_path) -> Report:
    """
    The whole report.
    :param portfolio: The workspace as read
    :param today: The date the projection starts from
    :param root: Where the pay-table cache lives, for tests
    :return: The lines, and whether the run failed
    :rtype: Report
    """

    report = Report()
    settings, problems = get_retirement()

    for problem in problems:
        report.say(mark="!", text=f"[RETIREMENT] {problem}")

    if settings is None:
        report.fail(f"No retirement date configured. {SETUP_HINT}")
        return report

    career: Career | None = read_career(settings=settings, report=report)
    loaded = load_tables(career=career, report=report, root=root) if career else None

    if career is None or loaded is None:
        return report

    tables, table_year = loaded

    def pay_for(grade: str, day: dt.date) -> float | None:
        table = tables.get(table_for(rank=grade) or "", {})
        return monthly_basic_pay(table=table, grade=grade, basd=career.basd, day=day)

    pension: Pension = project_pension(
        plan=settings.plan,
        retire_on=career.retire_on,
        basd=career.basd,
        current_grade=career.grade,
        promotions=career.promotions,
        pay_for=pay_for,
        table_year=table_year,
        raise_percent=settings.raise_percent,
    )
    describe_pension(pension=pension, report=report)

    start: float = retirement_portfolio(
        portfolio=portfolio, excluded=settings.exclude_accounts, report=report
    )
    months: int = completed_months(start=today, end=career.retire_on)
    balance: float = project_balance(
        start=start,
        months=months,
        annual_return=settings.return_percent,
        monthly_contribution=contribution_for(
            career=career,
            settings=settings,
            pay_for=pay_for,
            table_year=table_year,
            today=today,
        ),
    )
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
    report.say(
        mark="*",
        text=(
            f"Assumes {settings.raise_percent:g}%/yr pay raises from the "
            f"{table_year} table; nominal dollars, before tax."
        ),
    )

    return report
