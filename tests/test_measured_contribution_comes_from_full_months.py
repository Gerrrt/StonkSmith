# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""``monthly_contribution = measured`` projects what Monarch shows being saved.

The contribution outside the TSP was a typed figure, and a typed figure is the
saving someone means to do rather than the saving they do. Monarch's cash flow
measures the second, so the projection can stand on it -- but only on enough
of it, and only on whole months:

* measured from Monarch's average saving, it must project exactly what typing
  that figure would, or the two routes disagree about the same dollars;
* with too few full months it fails the command rather than projecting from
  one month with a bonus in it, or from nothing at all as $0;
* a spell of spending above income adds nothing, said out loud, rather than
  projecting a withdrawal the setting never asked for;
* without the setting, the cash flow is shown beside the stated figures and
  changes no number.

Nothing here touches the network or the real config file.
"""

import shutil
import tempfile
import unittest
from pathlib import Path

import stonksmith.etc.config as etc_config
from config_isolation import UserConfigMixin
from stonksmith.etc.cashflow import CashFlow, Month
from stonksmith.etc.config import get_retirement
from stonksmith.etc.retirement_report import MEASURED_MIN_MONTHS, Report, build
from test_retirement_projection_says_what_it_left_out import (
    CAREER,
    HERE,
    PORTFOLIO,
    TODAY,
)


def months(count: int, income: float, spending: float) -> CashFlow:
    """``count`` full months ending November 2026, and December in progress."""

    november: int = 2026 * 12 + 10
    full = tuple(
        Month(
            month=f"{index // 12}-{index % 12 + 1:02d}-01",
            income=income,
            spending=spending,
            complete=True,
        )
        for index in range(november - count + 1, november + 1)
    )

    # December is not over, and would make the saving look far larger.
    return CashFlow(months=(*full, Month("2026-12-01", income, 0.0, False)))


class _Cached(UserConfigMixin, unittest.TestCase):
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

    def write_config(self, body: str) -> None:
        """Replace this test's config and drop the cached copy."""

        etc_config.user_cfg_path.write_text(data=body)
        etc_config.reset_config_cache()

    def run_report(self, cashflow: CashFlow | None) -> Report:
        return build(
            portfolio=PORTFOLIO, today=TODAY, root=self.root, cashflow=cashflow
        )

    @staticmethod
    def portfolio_line(report: Report) -> str:
        return next(line for line in report.lines if line.startswith("[+] Portfolio:"))


class TheMonthsHelper(unittest.TestCase):
    def test_months_end_in_november_and_run_consecutively(self) -> None:
        listed = [m.month for m in months(13, 1.0, 1.0).months]

        self.assertEqual(listed[0], "2025-11-01")
        self.assertEqual(listed[-2:], ["2026-11-01", "2026-12-01"])
        self.assertEqual(len(set(listed)), 14)


class Measured(_Cached):
    config_body = CAREER + "monthly_contribution = measured\n"

    def test_the_setting_is_read_as_measured_not_refused_as_a_number(self) -> None:
        settings, problems = get_retirement()

        assert settings is not None
        self.assertTrue(settings.measured_contribution)
        self.assertEqual(settings.monthly_contribution, 0.0)
        self.assertEqual(problems, [])

    def test_it_projects_exactly_what_typing_the_saving_would(self) -> None:
        measured = self.run_report(months(12, income=6000.0, spending=5000.0))

        self.assertFalse(measured.failed, "\n".join(measured.lines))
        self.assertIn(
            "monthly_contribution: $1,000/mo, measured", "\n".join(measured.lines)
        )

        self.write_config(CAREER + "monthly_contribution = 1000\n")
        typed = self.run_report(None)

        self.assertEqual(self.portfolio_line(measured), self.portfolio_line(typed))

    def test_too_few_full_months_fail_rather_than_project(self) -> None:
        for cashflow in (None, months(MEASURED_MIN_MONTHS - 1, 6000.0, 5000.0)):
            report = self.run_report(cashflow)

            self.assertTrue(report.failed)
            self.assertIn("-M cashflow", "\n".join(report.lines))
            self.assertFalse(
                any(line.startswith("[+] Portfolio:") for line in report.lines)
            )

    def test_spending_above_income_adds_nothing_and_says_so(self) -> None:
        over = self.run_report(months(12, income=5000.0, spending=5500.0))

        self.write_config(CAREER)
        none = self.run_report(None)

        self.assertFalse(over.failed)
        self.assertIn("nothing is added outside the TSP", "\n".join(over.lines))
        self.assertEqual(self.portfolio_line(over), self.portfolio_line(none))


class Shown(_Cached):
    config_body = CAREER + "target_income = 60000\ninflation_percent = 0\n"

    def test_the_cash_flow_is_shown_and_changes_no_number(self) -> None:
        shown = self.run_report(months(12, income=6000.0, spending=5000.0))
        text = "\n".join(shown.lines)

        self.assertIn("spending $60,000/yr and saving $1,000/mo (17% of income)", text)
        # At 0% inflation the target in today's dollars is the target.
        self.assertIn("is about $60,000 today", text)
        self.assertNotIn("measured", text)
        self.assertEqual(
            self.portfolio_line(shown), self.portfolio_line(self.run_report(None))
        )


if __name__ == "__main__":
    unittest.main()
