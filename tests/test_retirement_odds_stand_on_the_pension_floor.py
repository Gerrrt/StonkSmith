# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""The retirement odds are a Monte Carlo that stands on the pension as a floor.

`stonksmithdb retirement` turns its single projected balance into a probability
when `[RETIREMENT] target_income` is set: the pension pays the first part of the
target whatever markets do, and random returns decide whether the portfolio
funds the rest for `years_in_retirement`. The bugs this file prevents are the
ones a Monte Carlo gets wrong while still printing a plausible percentage:

* a lognormal step without the -s^2/2 correction, whose *average* path runs
  ahead of the deterministic projection, so the odds come out rosier than the
  return the operator wrote;
* a simulation that does not reduce to the plain projection at zero volatility,
  which means it is replaying different deposits from the ones printed above it;
* withdrawals that never rise with inflation, which overstates how long a
  portfolio lasts by years;
* drawing the whole target from the portfolio, ignoring the pension, or
  running paths at all when the pension already covers it;
* a seed shared across paths, so one path failing early shifts every later
  path's markets, and a larger pension can lower the odds by luck;
* odds that move every run, which reads as news when it is noise;
* an unreadable target simulated at some default nobody wrote.
"""

import datetime as dt
import shutil
import tempfile
import unittest
from pathlib import Path

from config_isolation import UserConfigMixin
from stonksmith.etc.config import get_retirement
from stonksmith.etc.portfolio import AccountRow, HoldingRow, Portfolio
from stonksmith.etc.retirement_report import Report, build
from stonksmith.helpers.retirement import (
    Odds,
    project_balance,
    shortfall,
    simulate,
)

HERE = Path(__file__).resolve().parent
TODAY = dt.date(2026, 12, 4)


class TheSimulation(unittest.TestCase):
    """The pure half: helpers.retirement.simulate."""

    def test_zero_volatility_is_the_deterministic_projection(self) -> None:
        deposits = [500.0 + month for month in range(66)]
        odds = simulate(
            start=100_000.0,
            deposits=deposits,
            annual_return=6.0,
            volatility=0.0,
            gap=0.0,
            inflation=2.5,
            years=1,
            paths=3,
        )
        expected = project_balance(
            start=100_000.0,
            months=66,
            annual_return=6.0,
            monthly_contribution=lambda month: deposits[month],
        )

        for balance in odds.at_retirement:
            self.assertAlmostEqual(balance, expected, places=4)

    def test_the_average_path_is_the_projection_not_ahead_of_it(self) -> None:
        odds = simulate(
            start=100_000.0,
            deposits=[0.0] * 120,
            annual_return=6.0,
            volatility=20.0,
            gap=0.0,
            inflation=0.0,
            years=1,
            paths=20_000,
        )
        mean = sum(odds.at_retirement) / odds.paths
        expected = 100_000.0 * 1.06**10

        # Without the -s^2/2 the mean runs about 22% ahead over ten years at
        # 20% volatility. Sampling error on this mean is well under 1%.
        self.assertAlmostEqual(mean / expected, 1.0, delta=0.02)
        # And the median sits below the mean, as a lognormal's must.
        self.assertLess(odds.percentile(0.5), expected)

    def test_withdrawals_rise_with_inflation(self) -> None:
        def lasts(years: int, inflation: float) -> bool:
            odds = simulate(
                start=100.0,
                deposits=[],
                annual_return=0.0,
                volatility=0.0,
                gap=12.0,
                inflation=inflation,
                years=years,
                paths=1,
            )
            return odds.probability == 1.0

        # Flat: 12 a year from 100 lasts eight full years, not nine.
        self.assertTrue(lasts(years=8, inflation=0.0))
        self.assertFalse(lasts(years=9, inflation=0.0))
        # Rising 10% a year: six years draw 92.6, seven draw 113.8.
        self.assertTrue(lasts(years=6, inflation=10.0))
        self.assertFalse(lasts(years=7, inflation=10.0))

    def test_a_failed_path_records_when_it_ran_out(self) -> None:
        odds = simulate(
            start=100.0,
            deposits=[],
            annual_return=0.0,
            volatility=0.0,
            gap=12.0,
            inflation=0.0,
            years=30,
            paths=1,
        )

        self.assertEqual(odds.probability, 0.0)
        # 1 a month from 100 reaches exactly zero after month 100, which is
        # not yet short; month 101 is the first that goes below.
        self.assertAlmostEqual(odds.median_failure or 0.0, 101 / 12)

    def test_a_larger_pension_never_lowers_the_odds(self) -> None:
        def run(gap: float) -> Odds:
            return simulate(
                start=300_000.0,
                deposits=[1000.0] * 60,
                annual_return=6.0,
                volatility=18.0,
                gap=gap,
                inflation=2.5,
                years=30,
                paths=500,
            )

        runs = [run(gap) for gap in (40_000.0, 30_000.0, 20_000.0, 10_000.0)]
        found = [odds.probability for odds in runs]

        self.assertEqual(found, sorted(found), found)
        self.assertLess(found[0], found[-1])
        # The guarantee behind that: every path sees the same markets whatever
        # the gap. With one generator shared by all paths, a path that failed
        # early would leave draws for the next path to take, and the balances
        # on the retirement date would differ between these runs.
        for odds in runs[1:]:
            self.assertEqual(odds.at_retirement, runs[0].at_retirement)

    def test_the_same_inputs_give_the_same_odds(self) -> None:
        def run() -> tuple[float, float]:
            odds = simulate(
                start=200_000.0,
                deposits=[800.0] * 48,
                annual_return=6.0,
                volatility=15.0,
                gap=15_000.0,
                inflation=2.5,
                years=30,
                paths=300,
            )
            return odds.probability, odds.percentile(0.5)

        self.assertEqual(run(), run())

    def test_the_pension_comes_off_the_target_first(self) -> None:
        self.assertEqual(shortfall(target=60_000.0, pension=43_000.0), 17_000.0)
        self.assertEqual(shortfall(target=40_000.0, pension=43_000.0), 0.0)

    def test_nothing_drawn_means_nothing_fails_however_bad_the_markets(self) -> None:
        odds = simulate(
            start=1000.0,
            deposits=[],
            annual_return=-50.0,
            volatility=60.0,
            gap=0.0,
            inflation=2.5,
            years=30,
            paths=200,
        )

        self.assertEqual(odds.probability, 1.0)
        self.assertIsNone(odds.median_failure)

    def test_a_simulation_with_nothing_to_run_is_refused(self) -> None:
        for paths, years, annual_return in ((0, 30, 6.0), (10, 0, 6.0), (10, 30, -100)):
            with self.subTest(paths=paths, years=years), self.assertRaises(ValueError):
                simulate(
                    start=1.0,
                    deposits=[],
                    annual_return=annual_return,
                    volatility=15.0,
                    gap=1.0,
                    inflation=0.0,
                    years=years,
                    paths=paths,
                )


CAREER = """[TSP]
rank = W2
basd = 2008-06-01
member_contribution = 5
agency_contribution = 5

[RETIREMENT]
retire_on = 2030-06-01
plan = high3
promotions =
    W3 | 2027-03-01
"""

PORTFOLIO = Portfolio(
    accounts=(
        AccountRow(
            broker="tsp",
            source="tsp",
            account="TSP",
            account_key="a",
            value=150_000.0,
        ),
    ),
    holdings=(
        HoldingRow(
            broker="tsp",
            source="tsp",
            account="TSP",
            account_key="a",
            units_as_of="2026-12-04",
        ),
    ),
)


class _Cached(UserConfigMixin, unittest.TestCase):
    """A config body plus a pay-table cache holding the warrant officer page."""

    def setUp(self) -> None:
        super().setUp()
        self._cache = tempfile.TemporaryDirectory()
        self.root = Path(self._cache.name)
        shutil.copy(
            HERE / "dfas_basic_pay_wo.html", self.root / "dfas-basic-pay-WO-2026.html"
        )

    def tearDown(self) -> None:
        self._cache.cleanup()
        super().tearDown()

    def report(self) -> Report:
        return build(portfolio=PORTFOLIO, today=TODAY, root=self.root)


class NoTargetNoOdds(_Cached):
    config_body = CAREER

    def test_the_projection_alone_runs_no_simulation(self) -> None:
        text = "\n".join(self.report().lines)

        self.assertNotIn("Monte Carlo", text)
        self.assertNotIn("Odds", text)


class TargetAbovePension(_Cached):
    config_body = CAREER + "target_income = 70000\nsimulations = 500\n"

    def test_the_odds_are_printed_on_the_gap_above_the_pension(self) -> None:
        report = self.report()
        text = "\n".join(report.lines)

        self.assertFalse(report.failed, text)
        self.assertIn("Monte Carlo, 500 paths at 6%/yr with 15% volatility", text)
        self.assertIn("a $70,000.00/yr target from 2030-06-01", text)
        self.assertIn("the pension covers $", text)
        self.assertIn("rising 2.5%/yr for 30 years", text)
        self.assertIn("Odds the target lasts 30 years: ", text)
        self.assertIn("at the 10th percentile", text)

    def test_the_gap_is_the_target_less_the_printed_pension(self) -> None:
        lines = self.report().lines
        pension_line = next(line for line in lines if "Pension from" in line)
        odds_line = next(line for line in lines if "Monte Carlo" in line)

        def dollars(line: str, before: str, after: str) -> float:
            return float(line.split(before)[1].split(after)[0].replace(",", ""))

        pension = dollars(pension_line, "/mo, $", "/yr")
        gap = dollars(odds_line, "portfolio funds $", "/yr")

        self.assertAlmostEqual(pension + gap, 70_000.0, places=1)


class PensionCoversTarget(_Cached):
    config_body = CAREER + "target_income = 20000\n"

    def test_no_paths_are_run_when_nothing_is_at_risk(self) -> None:
        text = "\n".join(self.report().lines)

        self.assertIn("The pension alone covers the $20,000.00/yr target", text)
        self.assertNotIn("Monte Carlo", text)


class OddsSettings(UserConfigMixin, unittest.TestCase):
    config_body = (
        "[RETIREMENT]\nretire_on = 2030-06-01\ntarget_income = $65,000\n"
        "volatility_percent = 12\ninflation_percent = 3\n"
        "years_in_retirement = 35\nsimulations = 2000\n"
    )

    def test_each_option_is_read(self) -> None:
        settings, problems = get_retirement()

        assert settings is not None
        self.assertEqual(problems, [])
        self.assertEqual(settings.target_income, 65_000.0)
        self.assertEqual(settings.volatility_percent, 12.0)
        self.assertEqual(settings.inflation_percent, 3.0)
        self.assertEqual(settings.years_in_retirement, 35)
        self.assertEqual(settings.simulations, 2000)


class OddsDefaults(UserConfigMixin, unittest.TestCase):
    config_body = "[RETIREMENT]\nretire_on = 2030-06-01\n"

    def test_unset_means_off_with_stated_defaults(self) -> None:
        settings, problems = get_retirement()

        assert settings is not None
        self.assertEqual(problems, [])
        self.assertIsNone(settings.target_income)
        self.assertEqual(settings.volatility_percent, 15.0)
        self.assertEqual(settings.inflation_percent, 2.5)
        self.assertEqual(settings.years_in_retirement, 30)
        self.assertEqual(settings.simulations, 5000)


class UnreadableOddsSettings(UserConfigMixin, unittest.TestCase):
    config_body = (
        "[RETIREMENT]\nretire_on = 2030-06-01\ntarget_income = plenty\n"
        "years_in_retirement = 30.5\nsimulations = 5\n"
    )

    def test_a_bad_target_drops_the_odds_and_says_so(self) -> None:
        settings, problems = get_retirement()

        assert settings is not None
        self.assertIsNone(settings.target_income)
        self.assertIn(
            "target_income 'plenty' is not a number; no odds projected", problems
        )

    def test_bad_counts_fall_back_and_are_named(self) -> None:
        settings, problems = get_retirement()

        assert settings is not None
        self.assertEqual(settings.years_in_retirement, 30)
        self.assertEqual(settings.simulations, 5000)
        self.assertIn(
            "years_in_retirement 30.5 is not a whole number; using 30", problems
        )
        self.assertIn("simulations 5 is outside 100 to 100000; using 5000", problems)


class NonPositiveTarget(UserConfigMixin, unittest.TestCase):
    config_body = "[RETIREMENT]\nretire_on = 2030-06-01\ntarget_income = 0\n"

    def test_a_zero_target_is_refused_not_trivially_met(self) -> None:
        settings, problems = get_retirement()

        assert settings is not None
        self.assertIsNone(settings.target_income)
        self.assertTrue(any("target_income 0 is outside" in p for p in problems))


if __name__ == "__main__":
    unittest.main()
