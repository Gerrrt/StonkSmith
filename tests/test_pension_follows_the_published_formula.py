# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""A projected pension is multiplier x years x High-3, with High-3 taken month by month.

The bug this prevents is the tempting shortcut: pricing the pension off the
final grade's rate. A promotion inside the last three years moves only part of
the High-3 window, so the shortcut overstates the benefit by the difference for
every month before the promotion -- a few hundred dollars a month, for life,
that looks entirely like arithmetic.

Two smaller ways to be wrong ride along. A month the table has no rate for
must be left out and named, not averaged in as zero, which would understate
High-3 while looking computed. And fewer than twenty years must say there is
no regular retirement, not print a pension that would never be paid.

Pure functions only: no config, no database, no network.
"""

import datetime as dt
import unittest
from pathlib import Path

from stonksmith.helpers.dfas import basic_pay_table, monthly_basic_pay
from stonksmith.helpers.retirement import (
    Promotion,
    add_months,
    completed_months,
    project_balance,
    project_pension,
)

HERE = Path(__file__).resolve().parent
TABLE = basic_pay_table(
    html=(HERE / "dfas_basic_pay_wo.html").read_text(encoding="utf-8")
)
BASD = dt.date(2008, 6, 1)


def flat(rates: dict[str, float]):
    """A pay_for that ignores service: one rate per grade, None for the rest."""

    return lambda grade, day: rates.get(grade)


class PensionFormulaTests(unittest.TestCase):
    """The benefit is the statute's arithmetic on a month-by-month High-3."""

    def test_a_promotion_moves_only_the_months_after_it(self) -> None:
        # Retiring 2030-01-01: the window is 2027-01 through 2029-12. A
        # promotion on 2029-01-01 covers the last 12 months of it.
        pension = project_pension(
            plan="brs",
            retire_on=dt.date(2030, 1, 1),
            basd=dt.date(2010, 1, 1),
            current_grade="W-3",
            promotions=[Promotion(grade="W-4", effective=dt.date(2029, 1, 1))],
            pay_for=flat({"W-3": 6000.0, "W-4": 7200.0}),
            table_year=2026,
            raise_percent=0.0,
        )

        self.assertAlmostEqual(pension.high_three, (24 * 6000 + 12 * 7200) / 36)
        self.assertNotAlmostEqual(pension.high_three, 7200.0)
        self.assertEqual(pension.months_of_service, 240)
        self.assertAlmostEqual(pension.monthly, pension.high_three * 0.02 * 20)

    def test_legacy_high_three_pays_two_and_a_half_percent(self) -> None:
        def on(plan: str):
            return project_pension(
                plan=plan,
                retire_on=dt.date(2034, 1, 1),
                basd=dt.date(2010, 1, 1),
                current_grade="W-3",
                promotions=[],
                pay_for=flat({"W-3": 6000.0}),
                table_year=2026,
                raise_percent=0.0,
            )

        brs, legacy = on("brs"), on("high3")

        self.assertAlmostEqual(brs.monthly, 6000 * 0.02 * 24)
        self.assertAlmostEqual(legacy.monthly, 6000 * 0.025 * 24)

    def test_raises_compound_from_the_table_year(self) -> None:
        pension = project_pension(
            plan="brs",
            retire_on=dt.date(2029, 1, 1),
            basd=dt.date(2009, 1, 1),
            current_grade="W-2",
            promotions=[],
            pay_for=flat({"W-2": 1000.0}),
            table_year=2026,
            raise_percent=10.0,
        )

        # 2026, 2027 and 2028 each hold twelve months of the window.
        self.assertAlmostEqual(pension.high_three, (1000 + 1100 + 1210) / 3)

    def test_an_unpriced_month_is_named_rather_than_counted_as_zero(self) -> None:
        def pay_for(grade: str, day: dt.date) -> float | None:
            return None if day == dt.date(2029, 6, 1) else 5000.0

        pension = project_pension(
            plan="brs",
            retire_on=dt.date(2030, 1, 1),
            basd=dt.date(2008, 1, 1),
            current_grade="W-3",
            promotions=[],
            pay_for=pay_for,
            table_year=2026,
            raise_percent=0.0,
        )

        self.assertEqual(pension.unpriced, (dt.date(2029, 6, 1),))
        self.assertAlmostEqual(pension.high_three, 5000.0)

    def test_short_service_is_not_a_pension(self) -> None:
        pension = project_pension(
            plan="brs",
            retire_on=dt.date(2027, 12, 1),
            basd=dt.date(2008, 1, 1),
            current_grade="W-2",
            promotions=[],
            pay_for=flat({"W-2": 5000.0}),
            table_year=2026,
            raise_percent=0.0,
        )

        self.assertEqual(pension.months_of_service, 239)
        self.assertFalse(pension.eligible)

    def test_an_unknown_plan_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            project_pension(
                plan="redux",
                retire_on=dt.date(2030, 1, 1),
                basd=BASD,
                current_grade="W-2",
                promotions=[],
                pay_for=flat({}),
                table_year=2026,
                raise_percent=0.0,
            )

    def test_the_real_table_prices_every_month_of_a_warrant_career(self) -> None:
        pension = project_pension(
            plan="brs",
            retire_on=dt.date(2030, 6, 1),
            basd=BASD,
            current_grade="W-2",
            promotions=[Promotion(grade="W-3", effective=dt.date(2028, 6, 1))],
            pay_for=lambda grade, day: monthly_basic_pay(
                table=TABLE, grade=grade, basd=BASD, day=day
            ),
            table_year=2026,
            raise_percent=3.0,
        )

        self.assertEqual(pension.unpriced, ())
        self.assertGreater(pension.high_three, 0)
        self.assertEqual(pension.months_of_service, 22 * 12)


class CalendarTests(unittest.TestCase):
    """Months are whole, the way a retirement order counts them."""

    def test_completed_months_stop_short_of_an_unfinished_one(self) -> None:
        self.assertEqual(
            completed_months(dt.date(2010, 6, 15), dt.date(2030, 6, 14)), 239
        )
        self.assertEqual(
            completed_months(dt.date(2010, 6, 15), dt.date(2030, 6, 15)), 240
        )
        self.assertEqual(completed_months(dt.date(2030, 1, 1), dt.date(2020, 1, 1)), 0)

    def test_add_months_clamps_to_the_end_of_a_short_month(self) -> None:
        self.assertEqual(add_months(dt.date(2027, 1, 31), 1), dt.date(2027, 2, 28))
        self.assertEqual(add_months(dt.date(2028, 3, 1), -3), dt.date(2027, 12, 1))


class BalanceTests(unittest.TestCase):
    """Monthly compounding, contributions at month end."""

    def test_a_year_at_the_stated_rate_with_nothing_added(self) -> None:
        self.assertAlmostEqual(
            project_balance(
                start=1000.0,
                months=12,
                annual_return=6.0,
                monthly_contribution=lambda m: 0,
            ),
            1060.0,
        )

    def test_a_contribution_earns_nothing_in_the_month_it_lands(self) -> None:
        self.assertAlmostEqual(
            project_balance(
                start=0.0,
                months=1,
                annual_return=50.0,
                monthly_contribution=lambda m: 100,
            ),
            100.0,
        )


if __name__ == "__main__":
    unittest.main()
