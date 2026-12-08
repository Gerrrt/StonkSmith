# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""A medical retirement's odds are run against the regular plan's target and end.

`stonksmithdb retirement` prints odds for the medical scenario beside the
regular ones once both `disability_percent` and `target_income` are set. The
two numbers are only worth comparing if everything but the plan is held fixed,
and the bugs this file prevents are the ways that quietly stops being true:

* funding the same number of years from an earlier date, which ends the
  medical plan sooner and flatters it by exactly the years it starts early;
* simulating the target in the regular date's dollars from an earlier date,
  which asks the medical path for more than the regular one in real terms;
* a medical run that sees different markets from the regular one, so the gap
  between the two numbers is partly luck -- the check is that a medical
  retirement identical to the regular one prints identical odds;
* odds for a severance, which has no pension to stand on;
* medical odds with no target, which is the switch for all of them.
"""

import datetime as dt
import shutil
import tempfile
import unittest
from pathlib import Path

from config_isolation import UserConfigMixin
from stonksmith.etc.portfolio import AccountRow, HoldingRow, Portfolio
from stonksmith.etc.retirement_report import Report, build
from stonksmith.helpers.retirement import simulate

HERE = Path(__file__).resolve().parent
TODAY = dt.date(2026, 12, 4)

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


class AHorizonInMonths(unittest.TestCase):
    """The pure half: simulate() funds a horizon that is not whole years."""

    def test_the_months_given_are_the_months_funded(self) -> None:
        def lasts(months: int) -> bool:
            odds = simulate(
                start=100.0,
                deposits=[],
                annual_return=0.0,
                volatility=0.0,
                gap=12.0,
                inflation=0.0,
                years=30,
                paths=1,
                months=months,
            )
            return odds.probability == 1.0

        # A dollar a month from 100 lasts 100 months, whatever years says.
        self.assertTrue(lasts(months=100))
        self.assertFalse(lasts(months=101))

    def test_the_odds_report_the_horizon_they_ran(self) -> None:
        odds = simulate(
            start=100.0,
            deposits=[],
            annual_return=0.0,
            volatility=0.0,
            gap=0.0,
            inflation=0.0,
            years=30,
            paths=1,
            months=390,
        )

        self.assertEqual(odds.years, 32.5)

    def test_under_a_year_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            simulate(
                start=100.0,
                deposits=[],
                annual_return=0.0,
                volatility=0.0,
                gap=0.0,
                inflation=0.0,
                years=30,
                paths=1,
                months=11,
            )


class _Cached(UserConfigMixin, unittest.TestCase):
    """A config body plus a pay-table cache holding the warrant officer page."""

    portfolio: Portfolio = PORTFOLIO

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
        return build(portfolio=self.portfolio, today=TODAY, root=self.root)

    def text(self) -> str:
        report = self.report()
        text = "\n".join(report.lines)
        self.assertFalse(report.failed, text)
        return text


def percent(text: str, before: str) -> float:
    """The first percentage printed after a phrase."""

    return float(text.split(before)[1].split("%")[0])


class TwoYearsEarlier(_Cached):
    config_body = (
        CAREER
        + "target_income = 70000\nsimulations = 500\n"
        + "disability_percent = 40\nmedical_retire_on = 2028-06-01\n"
    )

    def test_the_medical_odds_are_printed_against_the_regular(self) -> None:
        text = self.text()

        self.assertIn("Medical: Monte Carlo, 500 paths", text)
        self.assertIn("the medical pension covers $", text)
        self.assertIn("Medical: odds the target lasts ", text)
        self.assertIn("Medical: portfolio on 2028-06-01: ", text)
        self.assertIn("Odds against regular: ", text)

    def test_it_runs_to_the_regular_end_not_thirty_years_from_its_own(self) -> None:
        text = self.text()

        self.assertIn("Medical odds run to the regular plan's end, 2060-06", text)
        self.assertIn("Medical: odds the target lasts 32 years", text)
        self.assertIn("Odds the target lasts 30 years", text)

    def test_the_target_is_restated_in_the_medical_dates_dollars(self) -> None:
        text = self.text()
        restated = 70_000 / 1.025**2

        self.assertIn(f"is ${restated:,.2f}/yr in 2028-06-01 dollars", text)
        self.assertIn(f"a ${restated:,.2f}/yr target from 2028-06-01", text)

    def test_the_comparison_line_carries_both_printed_odds(self) -> None:
        text = self.text()

        self.assertEqual(
            percent(text, "Odds against regular: "),
            percent(text, "Medical: odds the target lasts 32 years: "),
        )
        self.assertEqual(
            percent(text, "medical, "),
            percent(text, "Odds the target lasts 30 years: "),
        )


class TheSameRetirementByAnotherName(_Cached):
    # On the regular date with a rating under the service percentage, the
    # medical pension is the regular one to the cent, so only the dice could
    # make the odds differ.
    config_body = (
        CAREER + "target_income = 70000\nsimulations = 500\ndisability_percent = 30\n"
    )

    def test_it_prints_the_same_odds_as_the_regular(self) -> None:
        text = self.text()

        self.assertIn("set by service", text)
        self.assertEqual(
            percent(text, "Medical: odds the target lasts 30 years: "),
            percent(text, "Odds the target lasts 30 years: "),
        )


class MedicalPensionCoversTarget(_Cached):
    config_body = (
        CAREER
        + "target_income = 40000\nsimulations = 500\n"
        + "disability_percent = 75\nmedical_retire_on = 2028-06-01\n"
    )

    def test_no_medical_paths_run_and_the_odds_are_certain(self) -> None:
        text = self.text()

        self.assertIn("The medical pension alone covers the $", text)
        self.assertNotIn("Medical: Monte Carlo", text)
        self.assertIn("Odds against regular: 100.0% medical, 100.0% regular", text)


class NoTargetNoMedicalOdds(_Cached):
    config_body = CAREER + "disability_percent = 40\nmedical_retire_on = 2028-06-01\n"

    def test_the_medical_scenario_alone_runs_no_simulation(self) -> None:
        text = self.text()

        self.assertIn("Medical retirement on 2028-06-01", text)
        self.assertNotIn("Monte Carlo", text)
        self.assertNotIn("Odds", text)


class SeveranceHasNoOdds(_Cached):
    config_body = (
        CAREER.replace("basd = 2008-06-01", "basd = 2020-06-01")
        + "target_income = 70000\nsimulations = 500\n"
        + "disability_percent = 20\nmedical_retire_on = 2028-06-01\n"
    )

    def test_a_severance_runs_no_medical_paths(self) -> None:
        report = self.report()
        text = "\n".join(report.lines)

        self.assertIn("separation with severance pay", text)
        self.assertNotIn("Medical: Monte Carlo", text)
        self.assertNotIn("Odds against regular", text)


if __name__ == "__main__":
    unittest.main()
