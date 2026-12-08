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

**The odds are a Monte Carlo over the same cash flows.** The deterministic
projection says where the portfolio lands if every year returns exactly the
average; it cannot say how often the average is not enough. simulate() replays
the same deposits under random monthly returns, then draws on the portfolio for
whatever part of a spending target the pension does not cover, and counts the
paths that last. The pension is the floor: it is paid whatever markets do, so
only the gap above it is at risk, and a pension that covers the whole target
makes the odds certain. A medical retirement runs the same simulation on its
own pension, to the regular plan's end, so draw k is month k from today in
both runs and the two see the same markets.
"""

import datetime as dt
import math
import random
from collections.abc import Callable, Sequence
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
            grown(pay=rate, table_year=table_year, day=day, raise_percent=raise_percent)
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


#: Paths a simulation runs unless told otherwise. At 5,000 the 95% margin on
#: any probability is under 1.4 points, and a projection runs in about a second.
DEFAULT_PATHS = 5000

#: Seed for the generator. Fixed so the same inputs print the same odds every
#: run: a number that moved a point each night would read as news when it is
#: only noise.
DEFAULT_SEED = 1401


@dataclass(frozen=True, slots=True)
class Odds:
    """What a simulation found, path by path."""

    #: The portfolio on the retirement date on every path, sorted.
    at_retirement: tuple[float, ...]
    #: Years each failed path lasted before the gap emptied it, sorted.
    failed_after: tuple[float, ...]
    #: Years of retirement each path had to fund. Whole unless the run was
    #: given a horizon in months, as a medical retirement carried to the
    #: regular plan's end is.
    years: float

    @property
    def paths(self) -> int:
        """How many paths ran."""

        return len(self.at_retirement)

    @property
    def probability(self) -> float:
        """Share of paths that funded the target for every year, 0 to 1."""

        return 1 - len(self.failed_after) / self.paths if self.paths else 0.0

    @property
    def margin(self) -> float:
        """
        Half-width of the 95% interval on probability, from sampling alone.

        It says how much the number would move with another seed. It says
        nothing about whether the return and volatility assumed are right,
        which matters far more.
        """

        p: float = self.probability
        return 1.96 * math.sqrt(p * (1 - p) / self.paths) if self.paths else 0.0

    def percentile(self, share: float) -> float:
        """
        The retirement-day balance that share of paths fell at or below.
        :param share: 0 to 1, such as 0.1 for the 10th percentile
        :return: The balance, nearest rank
        :rtype: float
        """

        index: int = min(max(math.ceil(share * self.paths) - 1, 0), self.paths - 1)
        return self.at_retirement[index]

    @property
    def median_failure(self) -> float | None:
        """Median years a failed path lasted, or None when none failed."""

        if not self.failed_after:
            return None

        return self.failed_after[(len(self.failed_after) - 1) // 2]


def shortfall(target: float, pension: float) -> float:
    """
    The yearly spending the portfolio has to fund once the pension is paid.
    :param target: Yearly spending wanted, in retirement-date dollars
    :param pension: Yearly pension from the same date
    :return: The gap, never negative
    :rtype: float
    """

    return max(target - pension, 0.0)


def simulate(
    start: float,
    deposits: Sequence[float],
    annual_return: float,
    volatility: float,
    gap: float,
    inflation: float,
    years: int,
    paths: int = DEFAULT_PATHS,
    seed: int = DEFAULT_SEED,
    months: int | None = None,
) -> Odds:
    """
    Random returns over the deposits to retirement and the withdrawals after.

    Each month's growth is lognormal, with a log mean of ln(1 + r)/12 - s^2/2
    and s the annual volatility over root 12. The -s^2/2 is what keeps the
    *average* path on the deterministic projection: without it the mean runs
    ahead of project_balance by half the variance a year, and the odds come out
    rosier than the assumptions they were given.

    Before retirement a month grows and then takes that month's deposit, the
    order project_balance uses, so zero volatility reproduces it. After, a month
    grows and then pays a twelfth of the gap, raised by inflation once a year:
    the target rises with prices and so does a cost-of-living adjusted pension,
    so the part between them does too. A path fails the month its balance goes
    below zero.

    Each path draws from its own generator, seeded from the seed and the path's
    number, so a path's markets do not depend on how early the one before it
    failed. Two runs that differ only in the gap therefore see the same markets
    path for path, and a larger pension can only raise the odds, never lower
    them by luck. The same holds across two runs with different deposits: draw
    k on a path is month k from today in both, whichever phase it falls in, so
    a medical retirement and a regular one see the same market in the same
    calendar month, and the difference in their odds is the plan, not the dice.
    :param start: The portfolio today
    :param deposits: Dollars paid in each month from now to retirement
    :param annual_return: Mean nominal annual return, in percent
    :param volatility: Standard deviation of the annual return, in percent
    :param gap: Yearly withdrawal in the first year of retirement
    :param inflation: Yearly rise in that withdrawal, in percent
    :param years: Years of retirement to fund
    :param paths: How many paths to run
    :param seed: Seed for the generator
    :param months: Months of retirement to fund, in place of years x 12, for a
        horizon that is not whole years
    :return: What the paths found
    :rtype: Odds
    :raises ValueError: on fewer than one path or year, or a return at or below -100%
    """

    horizon: int = years * 12 if months is None else months

    if paths < 1 or horizon < 12:
        raise ValueError(f"A simulation needs a path and a year, not {paths}, {years}")

    if annual_return <= -100:
        raise ValueError(f"An annual return of {annual_return:g}% is not one")

    sigma: float = volatility / 100 / math.sqrt(12)
    mu: float = math.log(1 + annual_return / 100) / 12 - sigma * sigma / 2
    draws: list[float] = [
        gap / 12 * (1 + inflation / 100) ** (month // 12) for month in range(horizon)
    ]
    balances: list[float] = []
    failures: list[float] = []

    for path in range(paths):
        # Not a secret and not a key: reproducible market noise is the point,
        # so the seeded Mersenne Twister is the right generator, not secrets.
        gauss: Callable[[float, float], float] = random.Random(  # noqa: S311
            f"{seed}:{path}"
        ).gauss
        balance: float = start

        for deposit in deposits:
            balance = balance * math.exp(gauss(mu, sigma)) + deposit

        balances.append(balance)

        for month, draw in enumerate(draws):
            balance = balance * math.exp(gauss(mu, sigma)) - draw

            if balance < 0:
                failures.append((month + 1) / 12)
                break

    return Odds(
        at_retirement=tuple(sorted(balances)),
        failed_after=tuple(sorted(failures)),
        years=horizon / 12,
    )
