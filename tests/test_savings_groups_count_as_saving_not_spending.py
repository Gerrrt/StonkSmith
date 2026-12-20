# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""A category group named in ``[MONARCH] savings_groups`` is saving, not spending.

Monarch counts its own transfers as neither income nor spending, but a household
that budgets its brokerage and savings deposits files them under an expense
category group. Read as Monarch gives it, every dollar saved that way is a
dollar spent, and the savings rate -- and ``monthly_contribution = measured``
with it -- is too low by exactly what was saved. Pinned below:

* a named group leaves spending and joins saving, month by month, with income
  untouched, so the rate rises by what the group took and nothing else;
* the name is matched without regard to case or spacing, and a name no stored
  month has is said out loud rather than quietly leaving the rate where it was;
* the group is not ranked in "Where it went", since it was not spent;
* no setting, no change: the view is exactly what it was before the option
  existed;
* the measured retirement contribution follows the corrected saving;
* the setting is read from the config, one group per line.

The figures are invented.
"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import create_engine

import stonksmith.etc.portfolio as portfolio
from config_isolation import UserConfigMixin
from stonksmith.etc.cashflow import (
    DATABASE_NAME,
    CashFlow,
    Month,
    count_as_saving,
    report,
    save,
    top_groups,
    trailing,
)
from stonksmith.etc.config import get_monarch_savings_groups
from stonksmith.etc.stonksmithdb import StonkSmithDBMenu
from test_measured_contribution_comes_from_full_months import _Cached
from test_retirement_projection_says_what_it_left_out import CAREER

GROUPS: dict[tuple[str, str], float] = {
    ("2026-10-01", "Fixed Costs"): 3000.0,
    ("2026-10-01", "Brokerage Deposits"): 1500.0,
    ("2026-10-01", "Guilt-Free"): 500.0,
    ("2026-11-01", "Fixed Costs"): 3000.0,
    ("2026-11-01", "Brokerage Deposits"): 1000.0,
    ("2026-11-01", "Guilt-Free"): 1000.0,
    ("2026-12-01", "Brokerage Deposits"): 500.0,
}

STORED = CashFlow(
    months=(
        Month("2026-10-01", 6000.0, 5000.0, True),
        Month("2026-11-01", 6000.0, 5000.0, True),
        Month("2026-12-01", 3000.0, 500.0, False),
    ),
    groups=GROUPS,
    fetched_at="2026-12-20 03:00:00",
)


class CountAsSaving(unittest.TestCase):
    def test_a_named_group_moves_from_spending_to_saving(self) -> None:
        moved = count_as_saving(STORED, ["Brokerage Deposits"])
        october, november, december = moved.months

        self.assertEqual((october.spending, october.saving), (3500.0, 1500.0))
        self.assertEqual((november.spending, november.saving), (4000.0, 1000.0))
        self.assertEqual((december.spending, december.saving), (0.0, 500.0))
        self.assertEqual([m.income for m in moved.months], [6000.0, 6000.0, 3000.0])
        # Saved rises by exactly what the group took.
        self.assertEqual(october.saved, STORED.months[0].saved + 1500.0)
        self.assertEqual(moved.saving_groups, ("Brokerage Deposits",))
        self.assertEqual(moved.unmatched, ())

    def test_the_stored_cash_flow_is_left_as_it_was(self) -> None:
        count_as_saving(STORED, ["Brokerage Deposits"])

        self.assertEqual(STORED.months[0].spending, 5000.0)
        self.assertEqual(STORED.saving_groups, ())

    def test_case_and_spacing_are_not_compared(self) -> None:
        moved = count_as_saving(STORED, ["  brokerage   DEPOSITS "])

        self.assertEqual(moved.months[0].saving, 1500.0)
        self.assertEqual(moved.saving_groups, ("Brokerage Deposits",))

    def test_a_name_no_month_has_is_kept_to_be_reported(self) -> None:
        moved = count_as_saving(STORED, ["Brokerage Deposits", "Emergncy Fund"])

        self.assertEqual(moved.unmatched, ("Emergncy Fund",))
        lines, failed = report(moved)

        self.assertFalse(failed)
        self.assertTrue(
            any(line.startswith("[!]") and "'Emergncy Fund'" in line for line in lines)
        )

    def test_no_names_changes_nothing(self) -> None:
        for names in ([], ["", "   "]):
            self.assertIs(count_as_saving(STORED, names), STORED)

        lines, _ = report(STORED)

        self.assertNotIn("To savings", "\n".join(lines))
        self.assertNotIn("savings_groups", "\n".join(lines))


class TheView(unittest.TestCase):
    def setUp(self) -> None:
        self.moved = count_as_saving(STORED, ["Brokerage Deposits"])

    def test_the_average_counts_the_group_as_saved(self) -> None:
        summary = trailing(self.moved)

        assert summary is not None
        self.assertEqual(summary.spending, 7500.0)
        self.assertEqual(summary.saving, 2500.0)
        self.assertEqual(summary.saved, 4500.0)
        self.assertEqual(summary.monthly_saved, 2250.0)

    def test_the_group_is_not_ranked_as_where_the_money_went(self) -> None:
        summary = trailing(self.moved)

        assert summary is not None
        ranked = dict(top_groups(self.moved, summary))

        self.assertNotIn("Brokerage Deposits", ranked)
        self.assertEqual(ranked, {"Fixed Costs": 6000.0, "Guilt-Free": 1500.0})

    def test_the_report_shows_the_column_and_names_the_groups(self) -> None:
        text = "\n".join(report(self.moved)[0])

        self.assertIn("To savings", text)
        self.assertIn(
            "2026-10        $6,000       $3,500       $1,500       $2,500   42%", text
        )
        self.assertIn("savings_groups): Brokerage Deposits", text)
        self.assertIn("saved $4,500 (38% of income)", text)
        self.assertIn("$2,500 of the saving went to the savings groups", text)
        self.assertIn("Where it went: Fixed Costs 80%, Guilt-Free 20%", text)


class Config(UserConfigMixin, unittest.TestCase):
    config_body = (
        "[MONARCH]\nsavings_groups =\n    Brokerage Deposits\n\n    Emergency Fund\n"
    )

    def test_one_group_per_line(self) -> None:
        self.assertEqual(
            get_monarch_savings_groups(), ["Brokerage Deposits", "Emergency Fund"]
        )


class Unset(UserConfigMixin, unittest.TestCase):
    def test_the_shipped_default_names_no_group(self) -> None:
        self.assertEqual(get_monarch_savings_groups(), [])


class TheCommand(UserConfigMixin, unittest.TestCase):
    config_body = "[MONARCH]\nsavings_groups =\n    Brokerage Deposits\n"

    def test_stonksmithdb_cashflow_applies_the_setting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            engine = create_engine(f"sqlite:///{directory / DATABASE_NAME}")
            save(
                engine=engine,
                months=STORED.months,
                groups=GROUPS,
                readings=(),
                fetched_at=STORED.fetched_at,
            )
            engine.dispose()
            shell = StonkSmithDBMenu.__new__(StonkSmithDBMenu)
            shell.workspace = "test"
            shell.failed = False

            printed: list[str] = []

            with (
                patch.object(portfolio, "workspace_path", return_value=directory),
                patch("builtins.print", side_effect=printed.append),
            ):
                shell.do_cashflow("")

        self.assertFalse(shell.failed)
        self.assertIn(
            "$2,500 of the saving went to the savings groups", "\n".join(printed)
        )


class Measured(_Cached):
    config_body = CAREER + "monthly_contribution = measured\n"

    def test_the_measured_contribution_follows_the_corrected_saving(self) -> None:
        # Twelve months of $6,000 in and $5,000 out, $1,500 of it deposits.
        november: int = 2026 * 12 + 10
        months = tuple(
            Month(f"{i // 12}-{i % 12 + 1:02d}-01", 6000.0, 5000.0, True)
            for i in range(november - 11, november + 1)
        )
        groups = {(m.month, "Brokerage Deposits"): 1500.0 for m in months}
        stored = CashFlow(months=months, groups=groups)

        text = "\n".join(
            self.run_report(count_as_saving(stored, ["Brokerage Deposits"])).lines
        )

        self.assertIn("monthly_contribution: $2,500/mo, measured", text)
        self.assertIn("$1,500/mo of that saving is Monarch spending", text)


if __name__ == "__main__":
    unittest.main()
