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
* a database that would not open, an account with no balance, or a balance
  in another currency, each leaving the total wrong by its amount;
* a cached pay page that is an error page, is misaligned or has no year;
* a retirement date already past, or a TSP percentage that does not parse;
* a contribution priced a month late, or grown from the wrong table year.

Each must either be said in the output or fail the command. Nothing here
touches the network or the real config file.
"""

import datetime as dt
import shutil
import tempfile
import unittest
from pathlib import Path

import stonksmith.etc.config as etc_config
from config_isolation import UserConfigMixin
from stonksmith.etc.config import RetirementSettings
from stonksmith.etc.portfolio import AccountRow, HoldingRow, Portfolio
from stonksmith.etc.retirement_report import (
    Career,
    Contributions,
    PayTable,
    Report,
    build,
    pricer,
    working_months,
)
from stonksmith.helpers.retirement import Promotion, grown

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
    ),
    # The TSP account's units reach today, so no posting is outstanding.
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


class PastRetirement(_Cached):
    config_body = CAREER.replace("2030-06-01", "2026-01-01")

    def test_a_date_already_past_is_refused(self) -> None:
        report = self.run_report()

        self.assertTrue(report.failed)
        self.assertIn("is not in the future", self.text(report))
        self.assertNotIn("Pension from", self.text(report))


class AccountsThatCannotBeSummed(_Cached):
    config_body = CAREER

    def test_a_missing_balance_and_a_foreign_currency_both_fail(self) -> None:
        portfolio = Portfolio(
            accounts=(
                *PORTFOLIO.accounts,
                AccountRow(
                    broker="x", source="Broker", account="Blank", account_key="d"
                ),
                AccountRow(
                    broker="y",
                    source="Euro",
                    account="Depot",
                    account_key="e",
                    value=100.0,
                    currency="EUR",
                ),
            )
        )

        report = self.run_report(portfolio=portfolio)
        text = self.text(report)

        self.assertTrue(report.failed)
        self.assertIn("Broker / Blank has no balance recorded", text)
        self.assertIn("Euro / Depot is in EUR", text)
        self.assertIn("$1,500.00 today", text)


class BrokenCachedPage(_Cached):
    config_body = CAREER

    def write_page(self, html: str) -> None:
        for page in self.root.iterdir():
            page.unlink()
        (self.root / "dfas-basic-pay-WO-2026.html").write_text(html, encoding="utf-8")

    def test_an_error_page_is_refused_rather_than_priced_at_zero(self) -> None:
        self.write_page("<html><body>Service unavailable</body></html>")

        report = self.run_report()

        self.assertTrue(report.failed)
        self.assertIn("parsed to no rates", self.text(report))
        self.assertNotIn("Pension from", self.text(report))

    def test_a_page_with_no_effective_date_is_refused(self) -> None:
        html = (HERE / "dfas_basic_pay_wo.html").read_text(encoding="utf-8")
        self.write_page(html.replace("Effective January 1, 2026", ""))

        report = self.run_report()

        self.assertTrue(report.failed)
        self.assertIn("states no effective date", self.text(report))


class PromotionAfterRetirement(_Cached):
    config_body = CAREER + "    O1 | 2031-01-01\n"

    def test_a_grade_never_held_needs_no_table(self) -> None:
        report = self.run_report()

        self.assertFalse(report.failed, self.text(report))


class TspTypo(_Cached):
    config_body = CAREER.replace(
        "member_contribution = 5", "member_contribution = lots"
    )

    def test_an_unreadable_percentage_fails_rather_than_counting_as_zero(self) -> None:
        report = self.run_report()

        self.assertTrue(report.failed)
        self.assertIn(
            "member_contribution 'lots' is not a percentage", self.text(report)
        )


class NegativeRaise(_Cached):
    config_body = CAREER + "raise_percent = -5\n"

    def test_a_falling_pay_assumption_is_refused(self) -> None:
        self.assertIn(
            "raise_percent -5 is outside 0 to 25", self.text(self.run_report())
        )


class Pricing(unittest.TestCase):
    """The arithmetic between the cache and the pure helpers."""

    career = Career(
        grade="W-2",
        basd=dt.date(2008, 6, 1),
        retire_on=dt.date(2030, 6, 1),
        promotions=[Promotion(grade="W-3", effective=dt.date(2027, 1, 1))],
    )

    def test_each_family_grows_from_its_own_table_year(self) -> None:
        older = PayTable(rates={"W-2": {"Over 18": 1000.0}}, year=2025)
        newer = PayTable(rates={"O-1": {"Over 18": 1000.0}}, year=2026)
        pay_for, base = pricer(
            career=self.career, tables={"WO": older, "CO": newer}, raise_percent=10.0
        )
        day = dt.date(2027, 1, 1)

        self.assertEqual(base, 2025)
        # Grown from the base year, each lands on its own year's rate plus
        # only the raises after it: 1000 x 1.1^2 for the 2025 page and
        # 1000 x 1.1 for the 2026 one, not 1000 x 1.1^2 for both.
        for grade, expected in (("W-2", 1210.0), ("O-1", 1100.0)):
            rate = pay_for(grade, day)
            assert rate is not None
            self.assertAlmostEqual(
                grown(pay=rate, table_year=base, day=day, raise_percent=10.0),
                expected,
            )

    def test_a_contribution_is_priced_in_the_month_it_is_earned(self) -> None:
        def pay_for(grade: str, day: dt.date) -> float | None:
            return {"W-2": 1000.0, "W-3": 2000.0}[grade]

        paid = Contributions(
            career=self.career,
            settings=RetirementSettings(
                plan="brs",
                retire_on="2030-06-01",
                promotions=(),
                raise_percent=0.0,
                return_percent=0.0,
                monthly_contribution=0.0,
            ),
            pay_for=pay_for,
            table_year=2026,
            today=dt.date(2026, 12, 4),
            percent=10.0,
            posts=frozenset({(2026, 12), (2027, 1)}),
        )

        # Month 0 is December, still a W-2; the promotion lands in month 1.
        self.assertAlmostEqual(paid(0), 100.0)
        self.assertAlmostEqual(paid(1), 200.0)


class DamagedCache(_Cached):
    config_body = CAREER

    def test_a_page_that_is_not_text_fails_the_report_not_the_shell(self) -> None:
        for page in self.root.iterdir():
            page.write_bytes(b"\xff\xfe\x00not utf-8\x80")

        report = self.run_report()

        self.assertTrue(report.failed)
        self.assertIn("could not be read", self.text(report))


class SetupHint(_Cached):
    config_body = CAREER

    def test_the_cache_hint_names_everything_the_broker_needs(self) -> None:
        for page in self.root.iterdir():
            page.unlink()

        text = self.text(self.run_report())

        for setting in ("fund", "member_contribution", "agency_contribution"):
            self.assertIn(setting, text)


class SoonAfterAPromotion(_Cached):
    config_body = (
        CAREER.replace("rank = W2", "rank = W3")
        .replace("2030-06-01", "2028-06-01")
        .replace("W3 | 2028-06-01", "W3 | 2026-06-01")
    )

    def test_a_past_window_on_an_unstated_grade_is_flagged(self) -> None:
        text = self.text(self.run_report())

        self.assertIn("High-3 starts 2025-06, before today", text)

    def test_listing_the_earlier_grade_clears_the_warning(self) -> None:
        etc_config.reset_config_cache()
        path = Path(self._config_home.name) / "stonksmith.conf"
        path.write_text(self.config_body + "    W2 | 2020-06-01\n")
        etc_config.reset_config_cache()

        text = self.text(self.run_report())

        self.assertNotIn("before today", text)


class Horizon(unittest.TestCase):
    def test_the_month_before_retirement_still_gets_its_contribution(self) -> None:
        # Paid December 2026 through May 2030: 42 months, where completed
        # anniversary months would say 41 and drop May.
        self.assertEqual(
            working_months(today=dt.date(2026, 12, 4), retire_on=dt.date(2030, 6, 1)),
            42,
        )


def settings() -> RetirementSettings:
    return RetirementSettings(
        plan="brs",
        retire_on="2027-03-01",
        promotions=(),
        raise_percent=0.0,
        return_percent=0.0,
        monthly_contribution=0.0,
    )


class AlreadyPosted(UserConfigMixin, unittest.TestCase):
    """A contribution that posted before today is in the starting balance."""

    config_body = "[TSP]\ncontribution_day = 1\n"

    def test_this_months_posting_on_the_first_is_not_added_again(self) -> None:
        paid = Contributions.scheduled(
            retire_on=dt.date(2027, 3, 1),
            career=Pricing.career,
            settings=settings(),
            pay_for=lambda grade, day: 1000.0,
            table_year=2026,
            today=dt.date(2026, 12, 4),
            percent=10.0,
        )

        # December posted on the 1st, three days before the balance was read.
        # January and February are still to come; March is retirement.
        self.assertEqual(
            [
                paid(m)
                for m in range(
                    working_months(dt.date(2026, 12, 4), dt.date(2027, 3, 1))
                )
            ],
            [0.0, 100.0, 100.0],
        )


class PostedAtMonthEnd(UserConfigMixin, unittest.TestCase):
    """Unset, contributions post on the last day, so December's is still due."""

    def test_this_months_end_of_month_posting_is_still_ahead(self) -> None:
        paid = Contributions.scheduled(
            retire_on=dt.date(2027, 3, 1),
            career=Pricing.career,
            settings=settings(),
            pay_for=lambda grade, day: 1000.0,
            table_year=2026,
            today=dt.date(2026, 12, 4),
            percent=10.0,
        )

        self.assertEqual([paid(m) for m in range(3)], [100.0, 100.0, 100.0])


class PayCut(_Cached):
    config_body = CAREER.replace("W3 | 2028-06-01", "O1E | 2028-06-01")

    def setUp(self) -> None:
        super().setUp()
        shutil.copy(
            HERE / "dfas_basic_pay_co_fe.html",
            self.root / "dfas-basic-pay-CO_FE-2026.html",
        )

    def test_a_grade_change_that_lowers_pay_is_refused(self) -> None:
        report = self.run_report()

        self.assertTrue(report.failed, self.text(report))
        self.assertIn("Basic pay falls at W-2 to O-1E", self.text(report))
        self.assertNotIn("Pension from", self.text(report))


class StaleTspBalance(_Cached):
    config_body = CAREER.replace("[RETIREMENT]", "contribution_day = 1\n\n[RETIREMENT]")

    def portfolio(self, price_date: str, *units_as_of: str | None) -> Portfolio:
        return Portfolio(
            accounts=(
                AccountRow(
                    broker="tsp",
                    source="tsp",
                    account="TSP",
                    account_key="a",
                    value=1000.0,
                    as_of=price_date,
                ),
            ),
            holdings=tuple(
                HoldingRow(
                    broker="tsp",
                    source="tsp",
                    account="TSP",
                    account_key="a",
                    units_as_of=date,
                )
                for date in units_as_of
            ),
        )

    def test_a_fresh_price_on_units_short_of_the_latest_posting_fails(self) -> None:
        report = self.run_report(
            portfolio=self.portfolio("2026-12-03", "2026-09-30", "2026-11-01")
        )

        self.assertTrue(report.failed)
        self.assertIn(
            "has units through 2026-11-01, before the 2026-12-01 posting",
            self.text(report),
        )

    def test_an_old_price_on_fully_accrued_units_passes(self) -> None:
        report = self.run_report(
            portfolio=self.portfolio("2026-11-28", "2026-09-30", "2026-12-01")
        )

        self.assertFalse(report.failed, self.text(report))

    def test_units_with_no_date_fail_rather_than_pass(self) -> None:
        report = self.run_report(portfolio=self.portfolio("2026-12-03", None))

        self.assertTrue(report.failed)
        self.assertIn("records no date its units were true through", self.text(report))


class StatedHistory(_Cached):
    config_body = CAREER.replace("rank = W2", "rank = W3").replace(
        "W3 | 2028-06-01", "W2 | 2022-06-01\n    W3 | 2026-06-01"
    )

    def test_the_first_past_grade_is_where_history_starts_not_a_cut(self) -> None:
        report = self.run_report()

        self.assertNotIn("Basic pay falls", self.text(report))
        self.assertFalse(report.failed, self.text(report))


class OtherBrokersHoldings(_Cached):
    config_body = StaleTspBalance.config_body

    def test_a_same_key_holding_elsewhere_does_not_count_as_coverage(self) -> None:
        tsp = StaleTspBalance.portfolio(self, "2026-12-03", "2026-11-01")
        portfolio = Portfolio(
            accounts=tsp.accounts,
            holdings=(
                *tsp.holdings,
                HoldingRow(
                    broker="ally",
                    source="ally",
                    account="Brokerage",
                    account_key="a",
                    units_as_of="2026-12-02",
                ),
            ),
        )

        report = self.run_report(portfolio=portfolio)

        self.assertTrue(report.failed)
        self.assertIn("has units through 2026-11-01", self.text(report))


class TspExcluded(_Cached):
    config_body = CAREER + "return_percent = 0\nexclude_accounts =\n    tsp / TSP\n"

    def test_an_excluded_tsp_brings_no_contributions_back_in(self) -> None:
        text = self.text(self.run_report())

        self.assertIn("No TSP account is in the portfolio", text)
        # The 500 manual account alone, at 0%: with the TSP's deposits
        # projected anyway it would end well above where it starts.
        self.assertIn("$500.00 today, $500.00 by", text)


class HistoryShortOfTodaysRank(_Cached):
    config_body = CAREER.replace("rank = W2", "rank = W3").replace(
        "W3 | 2028-06-01", "W2 | 2022-06-01"
    )

    def test_a_history_that_stops_a_grade_short_fails(self) -> None:
        report = self.run_report()

        self.assertTrue(report.failed)
        self.assertIn(
            "puts you at W-2 today, but [TSP] rank says W-3", self.text(report)
        )
        self.assertNotIn("Pension from", self.text(report))


class NonFiniteBalance(_Cached):
    config_body = CAREER

    def test_an_infinite_balance_fails_rather_than_making_the_total_infinite(
        self,
    ) -> None:
        portfolio = Portfolio(
            accounts=(
                *PORTFOLIO.accounts,
                AccountRow(
                    broker="manual",
                    source="manual",
                    account="Typo",
                    account_key="z",
                    value=float("inf"),
                ),
            ),
            holdings=PORTFOLIO.holdings,
        )

        report = self.run_report(portfolio=portfolio)

        self.assertTrue(report.failed)
        self.assertIn("manual / Typo has a balance of inf", self.text(report))
        self.assertIn("$1,500.00 today", self.text(report))


if __name__ == "__main__":
    unittest.main()
