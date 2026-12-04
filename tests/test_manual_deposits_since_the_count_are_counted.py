"""A manual account on a recurring schedule is not short by every deposit since.

The manual broker values an account as a hand-typed unit count times a published
close. That count is true on the day it was typed and short by every deposit
since -- bounded, and self-correcting when the count is updated, but for an
account funded monthly from an app (a Trump Account is the case this was written
for) it is a mark that drifts low every single month until somebody types again.

[MANUAL] contributions states the schedule, and the module prices each deposit
since the count at the close on the day it posted. These cases pin the three
ways that goes quietly wrong: counting the deposit on the anchoring day twice,
treating an unpriceable month as a month with nothing in it, and an estimate
that silently stops landing because the account it names was renamed.
"""

import datetime as dt
import unittest
from argparse import Namespace
from typing import Any, ClassVar
from unittest.mock import MagicMock, patch

from config_isolation import UserConfigMixin
from stonksmith.etc.config import (
    ManualContribution,
    ManualHolding,
    get_manual_contributions,
)
from stonksmith.modules.manual_module import StonkSmithModule


class TheScheduleParsesWhatTheCommentPromises(UserConfigMixin, unittest.TestCase):
    config_body: str = (
        "[MANUAL]\n"
        "contributions =\n"
        "    Kid Trump Account | 100 | 15\n"
        "    No Day Given | 50\n"
        "    Zero | 0 | 1\n"
        "    Negative | -25 | 1\n"
        "    Day Out Of Range | 25 | 32\n"
        "    Not Money | lots | 1\n"
        "    Kid Trump Account | 200 | 1\n"
        "    Just A Name\n"
    )

    def setUp(self) -> None:
        super().setUp()
        self.found, self.refused = get_manual_contributions()

    def test_a_full_line_is_read(self) -> None:
        self.assertEqual(
            self.found["Kid Trump Account"],
            ManualContribution(name="Kid Trump Account", amount=100.0, day=15),
        )

    def test_the_day_is_optional(self) -> None:
        # None, not 1 or 31: the caller treats None as "last day of each month",
        # which is the default TSP's contribution_day already uses.
        self.assertIsNone(self.found["No Day Given"].day)

    def test_every_bad_line_is_named(self) -> None:
        # Six refusals: zero, negative, a day past 31, a non-number, a second
        # schedule for one account, and a line with no amount at all. Each one
        # would otherwise cost an account its estimate without a word.
        self.assertEqual(len(self.refused), 6)

    def test_a_second_schedule_for_one_account_is_refused_not_merged(self) -> None:
        # Summing would guess the operator meant two deposits; overwriting
        # would guess they meant the second. Either guess is a plausible wrong
        # number in every mark from here on.
        self.assertIn("Kid Trump Account | 200 | 1", self.refused)
        self.assertEqual(self.found["Kid Trump Account"].amount, 100.0)


class AScheduleNamingNoAccountIsReported(UserConfigMixin, unittest.TestCase):
    """A renamed account must not lose its estimate in silence."""

    config_body: str = (
        "[MANUAL]\n"
        "accounts =\n"
        "    Kid Trump Account | SPYM | 10 | 2026-08-10\n"
        "contributions =\n"
        "    Kid Trump Account | 100 | 15\n"
        "    Old Name | 50 | 1\n"
    )

    def setUp(self) -> None:
        super().setUp()
        from stonksmith.brokers.manual.broker import Manual

        self.broker = Manual()
        self.broker.args = Namespace(prices="")
        self.broker.logger = MagicMock()
        self.broker.fetch_quotes = MagicMock(return_value={dt.date(2026, 8, 14): 91.0})
        self.loaded: bool = self.broker.create_conn_obj()

    def test_the_matching_schedule_is_kept(self) -> None:
        self.assertTrue(self.loaded)
        self.assertEqual(list(self.broker.contributions), ["Kid Trump Account"])

    def test_the_orphan_is_named(self) -> None:
        said = " ".join(str(call) for call in self.broker.logger.fail.call_args_list)

        self.assertIn("Old Name", said)


class DepositsSinceTheCountArePriced(unittest.TestCase):
    """The mark is the anchored count plus what the schedule bought since."""

    #: A close for every day the test touches, distinct per month so a deposit
    #: priced on the wrong day shows up as the wrong unit count.
    CLOSES: ClassVar[dict[dt.date, float]] = {
        dt.date(2026, 8, 10): 90.0,
        dt.date(2026, 8, 15): 100.0,
        dt.date(2026, 9, 15): 125.0,
        dt.date(2026, 10, 15): 80.0,
        dt.date(2026, 10, 20): 110.0,
    }

    def setUp(self) -> None:
        self.held = ManualHolding(
            name="Kid Trump Account",
            symbol="SPYM",
            units=10.0,
            units_as_of="2026-08-15",
            cost_basis=900.0,
        )

        self.db = MagicMock()
        self.context = MagicMock()
        self.context.db = self.db

        self.connection = MagicMock()
        self.connection.accounts = [self.held]
        self.connection.contributions = {
            "Kid Trump Account": ManualContribution(
                name="Kid Trump Account", amount=100.0, day=15
            )
        }
        self.connection.priced.side_effect = self._priced

    def _priced(self, held: ManualHolding, day: dt.date) -> Any:
        on_or_before = [when for when in self.CLOSES if when <= day]

        if not on_or_before:
            return None

        when = max(on_or_before)
        return when, self.CLOSES[when]

    def _run(self, today: dt.date = dt.date(2026, 10, 20)) -> Any:
        fixed = MagicMock(wraps=dt.datetime)
        fixed.now.return_value = dt.datetime(
            today.year, today.month, today.day, 12, tzinfo=dt.UTC
        )

        with (
            patch("stonksmith.modules.manual_module.SnapshotDbProtocol", MagicMock),
            patch("stonksmith.modules.manual_module.sync"),
            patch("stonksmith.modules.manual_module.dt.datetime", fixed),
        ):
            StonkSmithModule().on_login(
                context=self.context, connection=self.connection
            )

        return self.db.save_snapshot.call_args.kwargs

    def test_the_anchoring_days_deposit_is_not_counted_twice(self) -> None:
        # The count is true as of 15 August, so the deposit that posted that
        # day is already in it. Counting it again is the one error this whole
        # path exists to avoid: two deposits since, September and October.
        holdings = self._run()["holdings"]

        self.assertEqual(len(holdings), 2)
        self.assertEqual(holdings[1].cost_basis, 200.0)

    def test_each_deposit_buys_at_its_own_days_close(self) -> None:
        # $100 at 125 in September and $100 at 80 in October. Priced at one
        # close for the window the answer would be 2.0 units at 100, or 1.818
        # at today's 110 -- a plausible number, and a wrong one.
        holdings = self._run()["holdings"]

        self.assertAlmostEqual(holdings[1].units, 100 / 125 + 100 / 80, places=9)

    def test_the_value_is_both_rows_at_todays_close(self) -> None:
        written = self._run()
        units = 10.0 + 100 / 125 + 100 / 80

        self.assertAlmostEqual(written["value"], units * 110.0, places=2)
        self.assertAlmostEqual(
            sum(row.value for row in written["holdings"]), written["value"], places=2
        )

    def test_the_estimate_is_its_own_row_and_says_so(self) -> None:
        # Folded into the anchored row, "how much of this is a guess" would be
        # answerable only from a log line nobody kept.
        holdings = self._run()["holdings"]

        self.assertEqual(holdings[0].units, 10.0)
        self.assertEqual(holdings[0].cost_basis, 900.0)
        self.assertIn("estimated", holdings[1].name)
        self.assertEqual(holdings[1].units_as_of, "2026-10-15")

    def test_an_unpriceable_month_is_said_not_zeroed(self) -> None:
        # Move the count back before the first close on file. July's deposit
        # has nothing to buy at; it is skipped and named, and the months that
        # can be priced still are.
        self.held = ManualHolding(
            name="Kid Trump Account",
            symbol="SPYM",
            units=10.0,
            units_as_of="2026-07-01",
        )
        self.connection.accounts = [self.held]

        holdings = self._run()["holdings"]
        said = " ".join(str(call) for call in self.context.log.highlight.call_args_list)

        self.assertIn("2026-07-15", said)
        self.assertEqual(holdings[1].cost_basis, 300.0)

    def test_an_account_with_no_schedule_writes_exactly_what_it_did(self) -> None:
        self.connection.contributions = {}

        written = self._run()

        self.assertEqual(len(written["holdings"]), 1)
        self.assertAlmostEqual(written["value"], 10.0 * 110.0, places=2)

    def test_a_count_with_no_deposit_since_adds_no_row(self) -> None:
        written = self._run(today=dt.date(2026, 8, 20))

        self.assertEqual(len(written["holdings"]), 1)


if __name__ == "__main__":
    unittest.main()
