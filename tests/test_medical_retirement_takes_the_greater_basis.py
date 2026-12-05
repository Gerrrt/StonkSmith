# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""A medical retirement pays the greater of service or a rating capped at 75%.

10 U.S.C. 1401, Formula No. 1, lets a member retired for disability take
whichever is larger: the plan's multiplier times years of service, or the DoD
disability rating capped at 75%. Both are applied to the same High-3 a regular
retirement uses. The bugs this file prevents are the
plausible ones:

* using only the rating, which underpays a long career with a low rating --
  22 years at 2.5% is 55%, and a 40% rating must not shrink that to 40%;
* using a flat 2.5% for everyone, which most older material still says but
  Pub. L. 114-92 replaced with section 1409's multiplier, so a BRS member's
  service half is 2.0% a year;
* letting a 100% rating pay 100%, past the statutory cap -- or capping the
  service alternative too, which Pub. L. 111-383 stopped, so 32 legacy years
  pay 80%;
* forgetting the 50% floor while on the temporary disability retired list;
* printing a pension for a rating under 30% short of twenty years, which is
  separation with severance pay and no pension at all;
* averaging 36 months for a member with fewer than 36 months of service,
  which prices months before the BASD that were never paid (10 U.S.C. 1407(c));
* a month the medical High-3 had no rate for, left out without a word;
* counting the medical date's own month of growth twice when the medical path
  is carried on to the regular date.

The report half pins that the scenario is only switched on by a rating, that a
rating which does not parse drops it with a line rather than projecting some
default, and that the comparison with the regular retirement is printed.
"""

import datetime as dt
import shutil
import tempfile
import unittest
from pathlib import Path

from config_isolation import UserConfigMixin
from stonksmith.etc.config import RetirementSettings, get_retirement
from stonksmith.etc.portfolio import AccountRow, HoldingRow, Portfolio
from stonksmith.etc.retirement_report import (
    Career,
    Pricing,
    Report,
    build,
    describe_medical,
)
from stonksmith.helpers.retirement import (
    MedicalPension,
    Pension,
    medical_pension,
    project_pension,
)

HERE = Path(__file__).resolve().parent
TODAY = dt.date(2026, 12, 4)


def longevity(plan: str, years: float, high_three: float = 8000.0) -> Pension:
    """A regular projection with the given service and High-3."""

    return Pension(
        plan=plan,
        retire_on=dt.date(2030, 1, 1),
        months_of_service=round(years * 12),
        high_three=high_three,
        multiplier=2.0 if plan == "brs" else 2.5,
        unpriced=(),
    )


def medical(plan: str, years: float, rating: float, tdrl: bool = False):
    """The medical pension on that projection."""

    return medical_pension(
        longevity=longevity(plan=plan, years=years), rating=rating, tdrl=tdrl
    )


class MedicalFormulaTests(unittest.TestCase):
    """The percentage is the statute's, applied to an unchanged High-3."""

    def test_a_rating_above_service_sets_the_percentage(self) -> None:
        pension: MedicalPension = medical(plan="high3", years=12, rating=60)

        self.assertAlmostEqual(pension.service_percent, 30.0)
        self.assertAlmostEqual(pension.percent, 60.0)
        self.assertEqual(pension.basis, "the rating")
        self.assertAlmostEqual(pension.monthly, 8000 * 0.60)

    def test_service_above_the_rating_is_not_cut_to_the_rating(self) -> None:
        pension = medical(plan="high3", years=22, rating=40)

        self.assertAlmostEqual(pension.percent, 55.0)
        self.assertEqual(pension.basis, "service")
        self.assertAlmostEqual(pension.monthly, 8000 * 0.55)

    def test_brs_service_counts_at_two_percent_not_two_and_a_half(self) -> None:
        pension = medical(plan="brs", years=18, rating=30)

        # 2.5% would be 45%; section 1409 makes it 2.0% under BRS.
        self.assertAlmostEqual(pension.percent, 36.0)

    def test_a_full_rating_is_capped_at_seventy_five_percent(self) -> None:
        pension = medical(plan="high3", years=10, rating=100)

        self.assertAlmostEqual(pension.percent, 75.0)
        self.assertEqual(pension.basis, "the 75% cap")
        self.assertAlmostEqual(pension.monthly, 6000.0)

    def test_service_past_thirty_years_is_not_capped(self) -> None:
        pension = medical(plan="high3", years=32, rating=40)

        self.assertAlmostEqual(pension.percent, 80.0)
        self.assertEqual(pension.basis, "service")
        self.assertAlmostEqual(pension.monthly, 6400.0)

    def test_the_tdrl_pays_at_least_half(self) -> None:
        on_list = medical(plan="brs", years=8, rating=30, tdrl=True)
        off_list = medical(plan="brs", years=8, rating=30)

        self.assertAlmostEqual(on_list.percent, 50.0)
        self.assertEqual(on_list.basis, "the TDRL floor")
        self.assertAlmostEqual(off_list.percent, 30.0)

    def test_the_tdrl_floor_does_not_lower_a_higher_rating(self) -> None:
        self.assertAlmostEqual(
            medical(plan="brs", years=8, rating=70, tdrl=True).percent, 70.0
        )

    def test_under_thirty_percent_and_twenty_years_is_severance(self) -> None:
        self.assertFalse(medical(plan="high3", years=15, rating=20).eligible)
        self.assertTrue(medical(plan="high3", years=20, rating=20).eligible)
        self.assertTrue(medical(plan="high3", years=6, rating=30).eligible)

    def test_a_rating_outside_zero_to_a_hundred_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            medical(plan="brs", years=10, rating=110)

    def test_short_service_averages_only_the_months_served(self) -> None:
        basd = dt.date(2025, 1, 1)
        priced: list[dt.date] = []

        def pay_for(grade: str, day: dt.date) -> float:
            priced.append(day)
            return 5000.0 if day >= basd else 1000.0

        pension = project_pension(
            plan="brs",
            retire_on=dt.date(2026, 7, 1),
            basd=basd,
            current_grade="W-1",
            promotions=[],
            pay_for=pay_for,
            table_year=2026,
            raise_percent=0.0,
        )

        self.assertEqual(pension.months_of_service, 18)
        self.assertEqual(len(priced), 18)
        self.assertEqual(min(priced), basd)
        self.assertAlmostEqual(pension.high_three, 5000.0)

    def test_under_a_month_of_service_still_has_a_pay_base(self) -> None:
        basd = dt.date(2026, 12, 1)
        pension = project_pension(
            plan="brs",
            retire_on=dt.date(2026, 12, 15),
            basd=basd,
            current_grade="W-1",
            promotions=[],
            pay_for=lambda grade, day: 5000.0 if day >= basd else None,
            table_year=2026,
            raise_percent=0.0,
        )

        self.assertEqual(pension.months_of_service, 0)
        self.assertAlmostEqual(pension.high_three, 5000.0)
        self.assertAlmostEqual(
            medical_pension(longevity=pension, rating=60, tdrl=False).monthly, 3000.0
        )

    def test_a_month_priced_from_the_basd_is_grown_to_the_basd_year(self) -> None:
        basd = dt.date(2027, 1, 1)
        pension = project_pension(
            plan="brs",
            retire_on=dt.date(2027, 1, 15),
            basd=basd,
            current_grade="W-1",
            promotions=[],
            pay_for=lambda grade, day: 5000.0 if day >= basd else None,
            table_year=2026,
            raise_percent=10.0,
        )

        # Looked up in January 2027, so grown one year from the 2026 table,
        # not priced in 2027 and grown as if it were December 2026.
        self.assertAlmostEqual(pension.high_three, 5500.0)

    def test_a_mid_month_basd_prices_the_first_month_from_the_basd(self) -> None:
        basd = dt.date(2025, 1, 15)
        priced: list[dt.date] = []

        def pay_for(grade: str, day: dt.date) -> float:
            priced.append(day)
            return 5000.0 if day >= basd else 1000.0

        pension = project_pension(
            plan="brs",
            retire_on=dt.date(2026, 7, 15),
            basd=basd,
            current_grade="W-1",
            promotions=[],
            pay_for=pay_for,
            table_year=2026,
            raise_percent=0.0,
        )

        self.assertEqual(min(priced), basd)
        self.assertAlmostEqual(pension.high_three, 5000.0)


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
            broker="tsp", source="tsp", account="TSP", account_key="a", value=1000.0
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

    def text(self) -> str:
        return "\n".join(self.report().lines)


class NoRatingNoScenario(_Cached):
    config_body = CAREER

    def test_the_regular_projection_alone_mentions_no_medical_retirement(
        self,
    ) -> None:
        self.assertNotIn("Medical", self.text())


class EarlierMedicalRetirement(_Cached):
    config_body = CAREER + "disability_percent = 50\nmedical_retire_on = 2029-06-01\n"

    def test_both_retirements_are_printed_and_compared(self) -> None:
        report = self.report()
        text = "\n".join(report.lines)

        self.assertFalse(report.failed, text)
        self.assertIn("Pension from 2030-06-01", text)
        self.assertIn("Medical retirement on 2029-06-01, 50% DoD rating", text)
        self.assertIn("2.5% x 21.00 years (52.50%)", text)
        self.assertIn("set by service", text)
        self.assertIn("Medical pension from 2029-06-01", text)
        self.assertIn("starting 12 months earlier", text)
        self.assertIn("By 2030-06-01 the medical path has drawn", text)

    def test_the_medical_pension_uses_its_own_high_three(self) -> None:
        lines = self.report().lines
        regular = next(line for line in lines if "legacy High-3:" in line)
        medical_line = next(line for line in lines if "Medical retirement" in line)

        def high_three(line: str) -> str:
            return line.split("High-3 $")[1].split("/mo")[0]

        # A year earlier is a year less of W-3 pay in the window.
        self.assertNotEqual(high_three(regular), high_three(medical_line))


class MidMonthMedicalDate(_Cached):
    config_body = (
        CAREER
        + "disability_percent = 50\nmedical_retire_on = 2029-06-15\n"
        + "return_percent = 6\n"
    )

    def test_the_medical_month_is_grown_once_not_twice(self) -> None:
        lines = self.report().lines

        def dollars(marker: str, after: str) -> float:
            line = next(line for line in lines if marker in line)
            return float(line.split(after)[1].split()[0].rstrip(",;").replace(",", ""))

        at_medical = dollars("Medical: portfolio", "portfolio $")
        at_regular = dollars("medical path has drawn", "portfolio is $")

        # Today (2026-12) to 2030-06-01 is 42 months, and to 2029-06-15 is 31
        # (June counted, since a posting can fall before the 15th). The gap
        # is 11 months; measuring it from the medical date would say 12.
        self.assertAlmostEqual(at_regular / at_medical, 1.06 ** (11 / 12), places=4)


class SameDayByDefault(_Cached):
    config_body = CAREER + "disability_percent = 70\n"

    def test_no_date_compares_on_the_regular_date(self) -> None:
        text = self.text()

        self.assertIn("Medical retirement on 2030-06-01", text)
        self.assertIn("more pension, starting the same month", text)
        self.assertNotIn("medical path has drawn", text)


class SeveranceIsNotAPension(_Cached):
    config_body = CAREER + "disability_percent = 20\nmedical_retire_on = 2027-06-01\n"

    def test_a_low_rating_short_of_twenty_fails_instead_of_a_pension(self) -> None:
        report = self.report()
        text = "\n".join(report.lines)

        self.assertTrue(report.failed)
        self.assertIn("severance pay, not retirement", text)
        self.assertNotIn("Medical pension from", text)


class UnreadableRating(_Cached):
    config_body = CAREER + "disability_percent = most\n"

    def test_a_rating_that_does_not_parse_drops_the_scenario_and_says_so(
        self,
    ) -> None:
        text = self.text()

        self.assertIn("disability_percent 'most' is not a number", text)
        self.assertNotIn("Medical retirement on", text)


class RatingTooHigh(_Cached):
    config_body = CAREER + "disability_percent = 140\n"

    def test_a_rating_past_a_hundred_is_named(self) -> None:
        self.assertIn("disability_percent 140 is outside 0 to 100", self.text())


class DateWithoutRating(_Cached):
    config_body = CAREER + "medical_retire_on = 2029-06-01\ntdrl = yes\n"

    def test_a_date_with_no_rating_is_named_not_ignored(self) -> None:
        self.assertIn("mean nothing without disability_percent", self.text())


class PastMedicalDate(_Cached):
    config_body = CAREER + "disability_percent = 50\nmedical_retire_on = 2026-01-01\n"

    def test_a_medical_date_already_past_is_refused(self) -> None:
        report = self.report()

        self.assertTrue(report.failed)
        self.assertIn(
            "medical_retire_on 2026-01-01 is not in the future", report.lines[-1]
        )


class MedicalUnpricedMonths(UserConfigMixin, unittest.TestCase):
    def test_a_month_with_no_rate_in_the_medical_window_is_named(self) -> None:
        gap = dt.date(2028, 3, 1)
        career = Career(
            grade="W-3",
            basd=dt.date(2008, 6, 1),
            retire_on=dt.date(2032, 6, 1),
            promotions=[],
            medical_on=dt.date(2029, 6, 1),
        )
        settings = RetirementSettings(
            plan="high3",
            retire_on="2032-06-01",
            promotions=(),
            raise_percent=0.0,
            return_percent=6.0,
            monthly_contribution=0.0,
            disability_percent=50.0,
            medical_retire_on="2029-06-01",
        )
        pricing = Pricing(
            settings=settings,
            pay_for=lambda grade, day: None if day == gap else 7000.0,
            table_year=2026,
            today=TODAY,
        )
        report = Report()

        describe_medical(
            career=career,
            regular=pricing.pension(career=career),
            start=1000.0,
            pricing=pricing,
            report=report,
        )

        self.assertIn(
            "No published rate for the grade held in 2028-03; left out of the "
            "medical High-3",
            "\n".join(report.lines),
        )


class MedicalDateBeforeService(_Cached):
    config_body = CAREER.replace("basd = 2008-06-01", "basd = 2030-01-01") + (
        "disability_percent = 60\nmedical_retire_on = 2029-01-01\n"
    )

    def test_a_date_before_the_basd_is_refused_not_paid(self) -> None:
        report = self.report()
        text = "\n".join(report.lines)

        self.assertTrue(report.failed)
        self.assertIn("is not after [TSP] basd 2030-01-01", text)
        self.assertNotIn("Medical pension from", text)


class TdrlSettings(UserConfigMixin, unittest.TestCase):
    config_body = (
        "[RETIREMENT]\nretire_on = 2030-06-01\ndisability_percent = 30%\n"
        "tdrl = maybe\nmedical_retire_on = June\n"
    )

    def test_an_unreadable_date_drops_the_scenario_and_says_so(self) -> None:
        settings, problems = get_retirement()

        assert settings is not None
        self.assertIsNone(settings.disability_percent)
        self.assertTrue(any("'June' is not a YYYY-MM-DD" in p for p in problems))


class TdrlYes(UserConfigMixin, unittest.TestCase):
    config_body = (
        "[RETIREMENT]\nretire_on = 2030-06-01\ndisability_percent = 30%\ntdrl = maybe\n"
    )

    def test_a_tdrl_value_that_is_not_yes_or_no_is_named(self) -> None:
        settings, problems = get_retirement()

        assert settings is not None
        self.assertEqual(settings.disability_percent, 30.0)
        self.assertEqual(settings.medical_retire_on, "2030-06-01")
        self.assertFalse(settings.tdrl)
        self.assertIn("tdrl 'maybe' is not yes or no; using no", problems)


if __name__ == "__main__":
    unittest.main()
