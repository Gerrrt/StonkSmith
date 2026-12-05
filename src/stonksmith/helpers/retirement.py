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

**A medical retirement is the same High-3 with a different percentage.** Under
10 U.S.C. 1401, Formula No. 1, a member retired for disability under chapter 61
takes the greater of the plan's multiplier times years of service or the DoD
disability rating, the rating capped at 75%. The service half has no cap of
its own: Pub. L. 111-383 struck the column that held all of it to 75%, so a
career past 30 years can earn more on service than any rating. Since the 2016
NDAA (Pub. L. 114-92) that multiplier is the one section 1409 sets, so 2.0%
under BRS and 2.5% under legacy High-3 -- not a flat 2.5% for everyone, which
is what a lot of older material still says. A member on the temporary
disability retired list is paid at least 50% while on it.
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

#: Most of the pay base the disability rating alone can pay. It does not cap
#: the service alternative. 10 U.S.C. 1401, Formula No. 1, column 2.
DISABILITY_CAP = 75.0

#: Least of the pay base paid while on the temporary disability retired list.
#: 10 U.S.C. 1401, Formula No. 2, column 3.
TDRL_FLOOR = 50.0

#: Lowest DoD rating that retires a member short of twenty years. Below it the
#: member is separated with severance pay instead. 10 U.S.C. 1201(b)(3).
MINIMUM_RATING = 30.0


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


@dataclass(frozen=True, slots=True)
class MedicalPension:
    """
    A chapter 61 disability retirement, built on the same High-3 as a regular one.

    The longevity half is a Pension at the medical retirement date: its High-3
    and its years of service are exactly what a regular retirement on that day
    would use. Only the percentage applied to High-3 differs.
    """

    longevity: Pension
    #: The DoD (not VA) disability rating, in percent.
    rating: float
    #: Whether the member is placed on the temporary disability retired list.
    tdrl: bool

    @property
    def service_percent(self) -> float:
        """Plan multiplier times years of service, before the cap."""

        return self.longevity.multiplier * self.longevity.years_of_service

    @property
    def floor(self) -> float:
        """The least share paid regardless of rating or service."""

        return TDRL_FLOOR if self.tdrl else 0.0

    @property
    def rated_percent(self) -> float:
        """The rating as the formula uses it: capped at 75%."""

        return min(self.rating, DISABILITY_CAP)

    @property
    def percent(self) -> float:
        """The share of High-3 paid: the greater basis, floored on the TDRL."""

        return max(self.service_percent, self.rated_percent, self.floor)

    @property
    def basis(self) -> str:
        """Which rule set the percentage, for the line that prints it."""

        if self.service_percent >= max(self.rated_percent, self.floor):
            return "service"

        if self.floor > self.rated_percent:
            return "the TDRL floor"

        return "the 75% cap" if self.rating > DISABILITY_CAP else "the rating"

    @property
    def monthly(self) -> float:
        """The gross monthly benefit, before any VA offset, tax or SBP premium."""

        return self.longevity.high_three * self.percent / 100

    @property
    def eligible(self) -> bool:
        """
        Whether this is a retirement at all, rather than severance.

        A rating of 30% retires a member at any length of service; twenty years
        retires one at any rating. Short of both, chapter 61 separates with a
        lump sum, which this does not project.
        """

        return self.rating >= MINIMUM_RATING or self.longevity.eligible


def medical_pension(longevity: Pension, rating: float, tdrl: bool) -> MedicalPension:
    """
    A disability retirement on the same date and High-3 as a regular projection.
    :param longevity: The regular projection at the medical retirement date
    :param rating: The DoD disability rating, 0 to 100
    :param tdrl: Whether the member goes to the temporary disability retired list
    :return: The disability pension
    :rtype: MedicalPension
    :raises ValueError: on a rating outside 0 to 100
    """

    if not 0 <= rating <= 100:
        raise ValueError(f"A disability rating is 0 to 100, not {rating:g}")

    return MedicalPension(longevity=longevity, rating=rating, tdrl=tdrl)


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
    served: int = completed_months(start=basd, end=retire_on)

    # Under 36 months of service the average is over the months served, not
    # 36 (10 U.S.C. 1407(c)). Only a medical retirement can be that short, and
    # reaching back before the BASD would price pay that was never earned.
    # Less than one completed month still prices one, from the BASD, rather
    # than averaging nothing into a pay base of zero.
    for back in range(min(HIGH_THREE_MONTHS, max(served, 1)), 0, -1):
        month: dt.date = add_months(retire_on.replace(day=1), -back)
        # A BASD after the first puts the first month served partly before
        # service: price it from the BASD, so the band is one actually held.
        day: dt.date = max(month, basd)
        grade: str = grade_on(current=current_grade, promotions=promotions, day=day)
        rate: float | None = pay_for(grade, day)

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
        months_of_service=served,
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
