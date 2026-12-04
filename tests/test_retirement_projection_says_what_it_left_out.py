# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""The retirement projection names every input it dropped, defaulted or could not find.

A projection compounds whatever goes into it for years, so a quiet omission
grows into a large wrong number that still looks like the operator's own. The
failures this pins are all of that kind:

* a 529 counted as retirement money because nobody listed it;
* a growth rate that did not parse, silently reset to the default;
* a missing pay table, or no configured date, producing a pension of nothing
  rather than an instruction;
* a database that would not open, leaving the total short by its balance.

Each must either be said in the output or fail the command. Nothing here
touches the network or the real config file.
"""

import datetime as dt
import shutil
import tempfile
import unittest
from pathlib import Path

from config_isolation import UserConfigMixin
from stonksmith.etc.portfolio import AccountRow, Portfolio
from stonksmith.etc.retirement_report import Report, build

HERE = Path(__file__).resolve().parent
TODAY = dt.date(2026, 12, 4)

CAREER = """[TSP]
rank = W2
basd = 2008-06-01
member_contribution = 5
agency_contribution = 5

[RETIREMENT]
retire_on = 2030-06-01
promotions =
    W3 | 2028-06-01
"""

PORTFOLIO = Portfolio(
    accounts=(
        AccountRow(
            broker="tsp", source="tsp", account="TSP", account_key="a", value=1000.0
        ),
        AccountRow(
            broker="manual",
            source="manual",
            account="Kid Trump Account",
            account_key="b",
            value=500.0,
        ),
        AccountRow(
            broker="schwab529plan",
            source="Schwab",
            account="529 Plan",
            account_key="c",
            beneficiary="Kid",
            value=9000.0,
        ),
    )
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

    def run_report(self, portfolio: Portfolio = PORTFOLIO) -> Report:
        return build(portfolio=portfolio, today=TODAY, root=self.root)

    def text(self, report: Report) -> str:
        return "\n".join(report.lines)


class TheHappyPath(_Cached):
    config_body = CAREER

    def test_a_full_career_projects_without_failing(self) -> None:
        report = self.run_report()

        self.assertFalse(report.failed, self.text(report))
        self.assertIn("Pension from 2030-06-01", self.text(report))
        self.assertIn("rule of thumb", self.text(report))

    def test_an_account_with_a_beneficiary_is_left_out_and_said(self) -> None:
        text = self.text(self.run_report())

        self.assertIn("Left out of the portfolio: Schwab / 529 Plan", text)
        # 1000 + 500: the 529's 9000 is not today's retirement money.
        self.assertIn("$1,500.00 today", text)


class ExcludedByName(_Cached):
    config_body = (
        CAREER
        + "exclude_accounts =\n    manual / Kid Trump Account\n    gone / Closed\n"
    )

    def test_a_listed_account_is_left_out_and_a_stale_name_is_flagged(self) -> None:
        text = self.text(self.run_report())

        self.assertIn("Left out of the portfolio: manual / Kid Trump Account", text)
        self.assertIn("$1,000.00 today", text)
        self.assertIn("'gone / Closed', which is not here", text)


class BadNumbersAreNamed(_Cached):
    config_body = CAREER + "return_percent = lots\nraise_percent = 400\n"

    def test_a_defaulted_rate_is_reported_not_silent(self) -> None:
        text = self.text(self.run_report())

        self.assertIn("return_percent 'lots' is not a number; using 6", text)
        self.assertIn("raise_percent 400 is outside", text)


class NothingConfigured(_Cached):
    config_body = ""

    def test_no_date_fails_with_the_setup_hint(self) -> None:
        report = self.run_report()

        self.assertTrue(report.failed)
        self.assertIn("retire_on = YYYY-MM-DD", self.text(report))


class NoPayTableCached(_Cached):
    config_body = CAREER

    def test_a_missing_table_names_the_command_that_caches_it(self) -> None:
        for page in self.root.iterdir():
            page.unlink()

        report = self.run_report()

        self.assertTrue(report.failed)
        self.assertIn("stonksmith tsp -M tsp", self.text(report))
        self.assertNotIn("Pension from", self.text(report))


class ShortCareer(_Cached):
    config_body = CAREER.replace("2030-06-01", "2027-06-01")

    def test_under_twenty_years_fails_instead_of_printing_a_pension(self) -> None:
        report = self.run_report()

        self.assertTrue(report.failed)
        self.assertIn("short of the 20", self.text(report))
        self.assertNotIn("Pension from", self.text(report))


class UnreadableDatabase(_Cached):
    config_body = CAREER

    def test_a_database_that_will_not_open_fails_the_run(self) -> None:
        portfolio = Portfolio(
            accounts=PORTFOLIO.accounts, unreadable=(("ally.db", "malformed"),)
        )

        report = self.run_report(portfolio=portfolio)

        self.assertTrue(report.failed)
        self.assertIn("ally.db could not be read", self.text(report))


class BadPromotionGrade(_Cached):
    config_body = CAREER.replace("W3 | 2028-06-01", "Chief | 2028-06-01")

    def test_a_grade_that_is_not_a_pay_grade_fails(self) -> None:
        report = self.run_report()

        self.assertTrue(report.failed)
        self.assertIn("'Chief' is not a pay grade", self.text(report))


if __name__ == "__main__":
    unittest.main()
