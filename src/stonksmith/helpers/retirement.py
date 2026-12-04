# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""
retirement.py: A military pension and the portfolio beside it, projected.

Pure -- numbers and dates in, numbers out. Nothing here reads config, fetches a
pay table or opens a database; the shell command that prints a projection does
those and hands the results in, the same split helpers.dfas keeps with the TSP
broker.

**The pension is the published formula applied to published pay.** A defined
benefit is multiplier x years of service x High-3, where High-3 is the average
of the 36 highest months of basic pay. Basic pay is the DFAS table the TSP
accrual already parses, looked up for the grade the member will hold in each of
those months and the service band they will be in. The multiplier is 2.0% under
the Blended Retirement System and 2.5% under the legacy High-3 system.

Three simplifications, each stated where it is made because a projection that
hides its assumptions is one nobody can check:

* **Future pay is today's table grown by a flat raise.** DFAS publishes only the
  current year, so a month in a later year is priced at today's rate for that
  grade and band, times (1 + raise) per year since the table took effect.
* **Years of service run from the BASD.** Retirement credits creditable service,
  which for most active-duty careers is the same span; breaks in service or
  reserve time are not modelled.
* **Months are whole.** Pay is looked up on the first of each month, and
  service is counted in completed months, the way a retirement order counts it.
"""

import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass

#: Months in the High-3 average, by statute.
HIGH_THREE_MONTHS = 36

#: Percent of High-3 earned per year of service.
MULTIPLIERS: dict[str, float] = {"brs": 2.0, "high3": 2.5}

#: Fewest years that earn a regular active-duty retirement.
MINIMUM_YEARS = 20


@dataclass(frozen=True, slots=True)
class Promotion:
    """A grade the member will hold from a date onwards."""

    grade: str
    effective: dt.date


@dataclass(frozen=True, slots=True)
class Pension:
    """The projected benefit and everything it was derived from."""

    plan: str
    retire_on: dt.date
    months_of_service: int
    high_three: float
    multiplier: float
    #: Months in the High-3 window that the table had no rate for. Not counted,
    #: and reported, rather than averaged in as zero.
    unpriced: tuple[dt.date, ...]

    @property
    def years_of_service(self) -> float:
        """Service in years, completed months only."""

        return self.months_of_service / 12

    @property
    def monthly(self) -> float:
        """The gross monthly benefit, before any tax or survivor premium."""

        return self.high_three * self.multiplier / 100 * self.years_of_service

    @property
    def eligible(self) -> bool:
        """Whether the service reaches a regular retirement at all."""

        return self.months_of_service >= MINIMUM_YEARS * 12


def add_months(day: dt.date, months: int) -> dt.date:
    """
    The same day of the month, some months on or back, clamped to month end.
    :param day: Where to start
    :param months: How many months, negative to go back
    :return: The shifted date
    :rtype: dt.date
    """

    index: int = day.year * 12 + day.month - 1 + months
    year, month = divmod(index, 12)
    month += 1

    for last in (31, 30, 29, 28):
        try:
            return dt.date(year, month, min(day.day, last))

        except ValueError:
            continue

    raise ValueError(f"no valid day in {year}-{month:02d}")


def completed_months(start: dt.date, end: dt.date) -> int:
    """
    Whole months from one date to another.
    :param start: The earlier date
    :param end: The later date
    :return: Completed months, never negative
    :rtype: int
    """

    months: int = (end.year - start.year) * 12 + (end.month - start.month)

    if end.day < start.day:
        months -= 1

    return max(months, 0)


def grade_on(current: str, promotions: list[Promotion], day: dt.date) -> str:
    """
    The grade held on a day: the newest promotion effective by then, else today's.
    :param current: The grade held now
    :param promotions: Expected promotions, in any order
    :param day: The day asked about
    :return: The grade
    :rtype: str
    """

    held: str = current
    latest: dt.date | None = None

    for step in promotions:
        if step.effective <= day and (latest is None or step.effective > latest):
            held, latest = step.grade, step.effective

    return held


def grown(pay: float, table_year: int, day: dt.date, raise_percent: float) -> float:
    """
    Today's published rate carried to the year a month falls in.
    :param pay: The rate the current table prints
    :param table_year: The year that table took effect
    :param day: The month being priced
    :param raise_percent: The assumed annual raise
    :return: The rate for that month
    :rtype: float
    """

    return pay * (1 + raise_percent / 100) ** (day.year - table_year)


def project_pension(
    plan: str,
    retire_on: dt.date,
    basd: dt.date,
    current_grade: str,
    promotions: list[Promotion],
    pay_for: Callable[[str, dt.date], float | None],
    table_year: int,
    raise_percent: float,
) -> Pension:
    """
    The pension a career ending on a date would earn.

    The High-3 window is the 36 months before the retirement date, priced month
    by month at the grade and service band of each one -- a promotion or a band
    step inside the window moves part of it, which is the whole reason the
    average is taken rather than the final rate. Pay only rises in this model,
    so the last 36 months are also the highest 36.
    :param plan: "brs" or "high3"
    :param retire_on: The retirement date
    :param basd: Basic Active Service Date
    :param current_grade: The grade held now
    :param promotions: Expected promotions
    :param pay_for: (grade, day) to the current table's monthly rate, or None
    :param table_year: The year the current table took effect
    :param raise_percent: Assumed annual pay raise
    :return: The projection
    :rtype: Pension
    :raises ValueError: on a plan this does not know
    """

    if plan not in MULTIPLIERS:
        known: str = ", ".join(sorted(MULTIPLIERS))
        raise ValueError(f"Unknown retirement plan {plan!r}; choose one of: {known}")

    priced: list[float] = []
    unpriced: list[dt.date] = []

    for back in range(HIGH_THREE_MONTHS, 0, -1):
        month: dt.date = add_months(retire_on.replace(day=1), -back)
        grade: str = grade_on(current=current_grade, promotions=promotions, day=month)
        rate: float | None = pay_for(grade, month)

        if rate is None:
            unpriced.append(month)
            continue

        priced.append(
            grown(
                pay=rate, table_year=table_year, day=month, raise_percent=raise_percent
            )
        )

    return Pension(
        plan=plan,
        retire_on=retire_on,
        months_of_service=completed_months(start=basd, end=retire_on),
        high_three=sum(priced) / len(priced) if priced else 0.0,
        multiplier=MULTIPLIERS[plan],
        unpriced=tuple(unpriced),
    )


def project_balance(
    start: float,
    months: int,
    annual_return: float,
    monthly_contribution: Callable[[int], float],
) -> float:
    """
    A balance grown monthly, with a contribution at the end of each month.
    :param start: The balance today
    :param months: Months until the date projected to
    :param annual_return: Nominal annual return, in percent
    :param monthly_contribution: Month index (0-based) to dollars paid in that month
    :return: The projected balance
    :rtype: float
    """

    rate: float = (1 + annual_return / 100) ** (1 / 12) - 1
    balance: float = start

    for month in range(months):
        balance = balance * (1 + rate) + monthly_contribution(month)

    return balance
