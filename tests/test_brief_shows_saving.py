# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""The brief carries what was saved and where Monarch's net worth went.

The figures are the ones `stonksmithdb cashflow` already shows, so each way the
brief could disagree with that view is pinned here:

* the month in progress reported as last month -- by the 20th it is two-thirds
  of a month's spending beside a whole paycheck, and reads as a record;
* `[MONARCH] savings_groups` applied by `cashflow` and not by the brief, so the
  two print different rates for the same months;
* Monarch's net worth shown as though it were the headline total, which covers
  a different set of accounts and no debts.

And the two that keep the page what it was: no cash flow read means no card,
not an empty one, and a name from the config is escaped like every other
string on the page.
"""

import datetime as dt
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import create_engine

from config_isolation import UserConfigMixin
from keyring_isolation import MemoryKeyringMixin
from stonksmith.etc.brief import CASH_FLOW_STALE_DAYS, Brief, saving
from stonksmith.etc.brief_html import render
from stonksmith.etc.cashflow import (
    DATABASE_NAME,
    CashFlow,
    Month,
    Reading,
    count_as_saving,
    save,
)
from stonksmith.etc.stonksmithdb import StonkSmithDBMenu

TODAY = dt.date(2026, 12, 20)
NOW = dt.datetime(2026, 12, 20, 6, 30, tzinfo=dt.UTC)

FLOW = CashFlow(
    months=(
        Month("2026-10-01", 6000.0, 4500.0, True),
        Month("2026-11-01", 6000.0, 5000.0, True),
        # Barely started: a paycheck in and little out yet.
        Month("2026-12-01", 3000.0, 200.0, False),
    ),
    groups={
        ("2026-10-01", "Fixed Costs"): 3500.0,
        ("2026-10-01", "Investments"): 1000.0,
        ("2026-11-01", "Fixed Costs"): 4000.0,
        ("2026-11-01", "Investments"): 1000.0,
    },
    readings=(
        Reading("2026-10-31", 100000.0),
        Reading("2026-11-30", 104000.0),
        Reading("2026-12-15", 105500.0),
    ),
    fetched_at="2026-12-19 03:00:00",
)


class TheFigures(unittest.TestCase):
    def test_nothing_read_is_no_section(self) -> None:
        self.assertIsNone(saving(cashflow=None, today=TODAY))
        self.assertIsNone(saving(cashflow=CashFlow(), today=TODAY))

    def test_the_month_in_progress_is_not_last_month(self) -> None:
        entry = saving(cashflow=FLOW, today=TODAY)

        assert entry is not None and entry.last is not None
        self.assertEqual(entry.last.month, "2026-11-01")
        self.assertAlmostEqual(entry.last.saved, 1000.0)

    def test_the_rate_averages_full_months_only(self) -> None:
        entry = saving(cashflow=FLOW, today=TODAY)

        assert entry is not None and entry.trailing is not None
        self.assertEqual(entry.trailing.months, 2)
        # (12,000 - 9,500) / 12,000, with December's 93% left out.
        self.assertAlmostEqual(entry.trailing.rate or 0.0, 2500.0 / 12000.0)

    def test_savings_groups_move_the_rate_as_cashflow_does(self) -> None:
        entry = saving(
            cashflow=count_as_saving(cashflow=FLOW, names=["investments"]),
            today=TODAY,
        )

        assert entry is not None and entry.trailing is not None
        self.assertAlmostEqual(entry.trailing.rate or 0.0, 4500.0 / 12000.0)
        self.assertEqual(entry.saving_groups, ("Investments",))

    def test_net_worth_is_month_end_and_latest(self) -> None:
        entry = saving(cashflow=FLOW, today=TODAY)

        assert entry is not None
        self.assertEqual(
            entry.worth,
            (
                ("2026-10-01", 100000.0),
                ("2026-11-01", 104000.0),
                ("2026-12-01", 105500.0),
            ),
        )
        self.assertEqual(entry.latest, ("2026-12-15", 105500.0))

    def test_an_old_read_is_stale(self) -> None:
        fresh = saving(cashflow=FLOW, today=TODAY)
        late = saving(
            cashflow=FLOW,
            today=dt.date(2026, 12, 19) + dt.timedelta(days=CASH_FLOW_STALE_DAYS + 1),
        )

        assert fresh is not None and late is not None
        self.assertFalse(fresh.stale)
        self.assertTrue(late.stale)

    def test_an_unreadable_stamp_is_not_fresh(self) -> None:
        entry = saving(
            cashflow=CashFlow(months=FLOW.months, fetched_at="whenever"), today=TODAY
        )

        assert entry is not None
        self.assertTrue(entry.stale)
        self.assertEqual(entry.read_on, "")

    def test_no_full_month_still_shows_net_worth(self) -> None:
        entry = saving(
            cashflow=CashFlow(
                months=(FLOW.months[-1],),
                readings=FLOW.readings,
                fetched_at=FLOW.fetched_at,
            ),
            today=TODAY,
        )

        assert entry is not None
        self.assertIsNone(entry.last)
        self.assertIsNone(entry.trailing)
        self.assertIsNotNone(entry.latest)


class ThePage(UserConfigMixin, unittest.TestCase):
    def _page(self, cashflow: CashFlow | None) -> str:
        return render(
            brief=Brief(saving=saving(cashflow=cashflow, today=TODAY)), now=NOW
        )

    def test_no_cash_flow_draws_no_card(self) -> None:
        self.assertNotIn("<h2>Saving</h2>", self._page(cashflow=None))

    def test_the_card_names_the_month_and_the_rate(self) -> None:
        page = self._page(cashflow=FLOW)

        self.assertIn("<h2>Saving</h2>", page)
        self.assertIn("Saved in November 2026", page)
        self.assertIn("▲ $1,000.00", page)
        self.assertIn("20.83%", page)
        self.assertIn("over 2 full months", page)

    def test_monarch_net_worth_says_whose_it_is(self) -> None:
        page = self._page(cashflow=FLOW)

        self.assertIn("Net Worth (Monarch)", page)
        self.assertIn("debts included", page)
        self.assertIn("$105,500.00", page)
        self.assertIn("▲ $5,500.00 since October 2026", page)

    def test_a_stale_read_says_how_to_refresh(self) -> None:
        page = render(
            brief=Brief(
                saving=saving(cashflow=FLOW, today=dt.date(2027, 3, 1)),
            ),
            now=NOW,
        )

        self.assertIn("stonksmith monarch -M cashflow", page)

    def test_a_config_name_is_escaped(self) -> None:
        page = self._page(
            cashflow=count_as_saving(cashflow=FLOW, names=["<script>x</script>"])
        )

        self.assertNotIn("<script>", page)
        self.assertIn("&lt;script&gt;", page)


class TheCommand(UserConfigMixin, MemoryKeyringMixin, unittest.TestCase):
    """`brief` reads the stored cash flow from the workspace, without writing it."""

    def setUp(self) -> None:
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "default").mkdir()

    def _run(self) -> tuple[bool, str]:
        shell = StonkSmithDBMenu.__new__(StonkSmithDBMenu)
        shell.workspace = "default"
        shell.failed = False

        with (
            patch("stonksmith.etc.portfolio.workspace_dir", str(object=self.root)),
            patch("stonksmith.etc.paths.reports_path", self.root / "reports"),
            patch("stonksmith.etc.paths.baseline_path", self.root / "baseline.json"),
            patch("webbrowser.open"),
            patch("builtins.print"),
        ):
            shell.do_brief("--no-open")

        pages = sorted((self.root / "reports").glob("*.html"))

        return shell.failed, pages[-1].read_text(encoding="utf-8") if pages else ""

    def test_a_stored_read_reaches_the_page(self) -> None:
        engine = create_engine(f"sqlite:///{self.root / 'default' / DATABASE_NAME}")
        save(
            engine=engine,
            months=FLOW.months,
            groups=FLOW.groups,
            readings=FLOW.readings,
            fetched_at=dt.datetime.now(tz=dt.UTC).strftime("%Y-%m-%d %H:%M:%S"),
        )
        engine.dispose()

        _, page = self._run()

        self.assertIn("<h2>Saving</h2>", page)
        self.assertIn("Net Worth (Monarch)", page)

    def test_no_monarch_database_is_no_card_and_no_file(self) -> None:
        _, page = self._run()

        self.assertNotIn("<h2>Saving</h2>", page)
        self.assertFalse((self.root / "default" / DATABASE_NAME).exists())


if __name__ == "__main__":
    unittest.main()
