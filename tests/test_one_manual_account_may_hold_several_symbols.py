# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""Lines sharing a name are one manual account, with one total and one deposit.

[MANUAL] accounts carried one symbol per line and every line was its own
account, so an account holding a fund and a gifted share could not be stated.
Writing it as two lines with one name looked right and was wrong twice: it made
two accounts, and a monthly deposit keyed on the name was estimated into both.

The ways the merged account could still lie are what these cases pin:

* a total missing a holding whose price did not load reads as a loss, so the
  account is skipped whole;
* an account that already has history keeps its key, whatever order the lines
  are in now, because a new key starts a second account beside the old one;
* an account no line writes any more is still added into every total at its last
  value, so the run names it, with the id that removes it.
"""

import datetime as dt
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from typing import Any, ClassVar
from unittest.mock import MagicMock, patch

from config_isolation import UserConfigMixin
from keyring_isolation import MemoryKeyringMixin
from stonksmith.brokers.manual.broker import Manual
from stonksmith.etc.broker_db import BrokerDatabase
from stonksmith.etc.config import get_manual_accounts
from stonksmith.etc.harvest import scheduled_purchases
from stonksmith.etc.infrastructure import create_db_engine
from stonksmith.etc.records import AccountIdentity, Holding
from stonksmith.modules.manual_module import StonkSmithModule

TODAY: dt.date = dt.datetime.now(tz=dt.UTC).date()
YESTERDAY: dt.date = TODAY - dt.timedelta(days=1)
COUNTED: dt.date = TODAY - dt.timedelta(days=40)

FUND: str = f"Kid Account | SPYM | 10 | {COUNTED} | 900"
GIFT: str = f"Kid Account | GIFT | 2 | {YESTERDAY}"


class ManualRun(MemoryKeyringMixin, UserConfigMixin, unittest.TestCase):
    """The real broker, module and database, with only the quote feed faked."""

    config_body: str = f"[MANUAL]\naccounts =\n    {FUND}\n    {GIFT}\n"

    #: Symbol to its closes. The fund's newest is a day older than the gift's.
    closes: ClassVar[dict[str, dict[dt.date, float]]] = {
        "SPYM": {COUNTED - dt.timedelta(days=5): 80.0, YESTERDAY: 100.0},
        "GIFT": {COUNTED - dt.timedelta(days=5): 120.0, TODAY: 150.0},
    }

    def setUp(self) -> None:
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        engine = create_db_engine(db_path=Path(tmp.name) / "manual.db")
        self.addCleanup(engine.dispose)
        self.db = BrokerDatabase(db_engine=engine, broker="manual")
        self.addCleanup(self.db.shutdown_db)
        self.log = MagicMock()

    def store(self, key: str, name: str) -> None:
        """An account an earlier run wrote."""

        self.db.save_snapshot(
            account=AccountIdentity(
                account_key=key, display_name=name, source="manual"
            ),
            scraped_at="2026-01-02 18:30:00",
            as_of="2026-01-02",
            value=1.0,
            holdings=[Holding(symbol="SPYM", units=1.0, value=1.0)],
        )

    def run_manual(self) -> bool | None:
        """One `stonksmith manual -M manual`, short of the network and sheet."""

        broker = Manual()
        broker.args = Namespace(prices="")
        broker.logger = self.log

        def fetch(symbol: str) -> dict[dt.date, float] | None:
            return self.closes.get(symbol)

        broker.fetch_quotes = fetch  # type: ignore[method-assign]

        if not broker.create_conn_obj() or not broker.verify_access():
            return False

        context = MagicMock(db=self.db, log=self.log)

        with patch("stonksmith.modules.manual_module.sync"):
            return StonkSmithModule().on_login(context=context, connection=broker)

    def current(self) -> dict[str, Any]:
        """Account key to its newest value."""

        return {row[0]: row[5] for row in self.db.get_current_accounts()}

    def said(self) -> str:
        """Everything reported as a problem."""

        return "\n".join(
            str(call.kwargs["msg"])
            for call in (*self.log.fail.mock_calls, *self.log.highlight.mock_calls)
        )


class LinesSharingANameAreOneAccount(ManualRun):
    def test_one_account_with_one_total(self) -> None:
        self.assertTrue(self.run_manual())
        self.assertEqual(self.current(), {"SPYM - Kid Account": 1300.0})

    def test_each_symbol_is_its_own_holding(self) -> None:
        self.run_manual()

        # Columns: symbol, units, price, value, cost basis and the count's date.
        self.assertEqual(
            [
                (r[2], r[5], r[6], r[7], r[10], r[14])
                for r in self.db.get_current_holdings()
            ],
            [
                ("SPYM", 10.0, 100.0, 1000.0, 900.0, str(COUNTED)),
                ("GIFT", 2.0, 150.0, 300.0, None, str(YESTERDAY)),
            ],
        )

    def test_the_total_is_as_old_as_its_oldest_price(self) -> None:
        # The newer date would let a fund whose feed stopped look fresh for as
        # long as anything beside it kept trading.
        self.run_manual()

        self.assertEqual(self.db.get_current_accounts()[0][7], str(YESTERDAY))


class TheDepositBuysOnlyTheFirstSymbol(ManualRun):
    config_body: str = (
        f"[MANUAL]\naccounts =\n    {FUND}\n    {GIFT}\n"
        f"contributions =\n    Kid Account | 80 | {YESTERDAY.day}\n"
    )

    def test_a_gift_is_not_bought_again_every_month(self) -> None:
        self.run_manual()
        estimated = [
            row[2]
            for row in self.db.get_current_holdings()
            if "estimated" in (row[4] or "")
        ]

        self.assertEqual(set(estimated), {"SPYM"})
        self.assertEqual(len(estimated), 1)

    def test_harvest_expects_the_purchase_the_mark_estimated(self) -> None:
        # Two readers of one schedule: harvest naming the gift would warn of a
        # wash sale nobody will cause and miss the one the deposit does.
        found, _ = scheduled_purchases()

        self.assertEqual(
            [(plan.symbol, plan.identity) for plan in found],
            [("SPYM", ("manual", "SPYM - Kid Account"))],
        )

    def test_harvest_names_the_account_history_is_stored_under(self) -> None:
        found, _ = scheduled_purchases(stored={"GIFT - Kid Account"})

        self.assertEqual(found[0].symbol, "SPYM")
        self.assertEqual(found[0].identity, ("manual", "GIFT - Kid Account"))


class AMissingPriceSkipsTheWholeAccount(ManualRun):
    config_body: str = (
        f"[MANUAL]\naccounts =\n    {FUND}\n    {GIFT}\n"
        f"    Other | SPYM | 1 | {COUNTED}\n"
    )
    closes: ClassVar[dict[str, dict[dt.date, float]]] = {"SPYM": {YESTERDAY: 100.0}}

    def test_a_partial_total_is_not_written(self) -> None:
        self.assertTrue(self.run_manual())
        self.assertEqual(self.current(), {"SPYM - Other": 100.0})

    def test_the_symbol_and_the_account_are_named(self) -> None:
        self.run_manual()

        self.assertIn("No published close for 'GIFT', so 'Kid Account'", self.said())

    def test_the_skipped_account_is_not_called_left_over(self) -> None:
        # Its line is still there. Advice to delete it would cost its history
        # over one bad night at the quote feed.
        self.store(key="SPYM - Kid Account", name="Kid Account")
        self.run_manual()

        self.assertNotIn("delete account", self.said())


class NothingPricedIsAFailure(ManualRun):
    closes: ClassVar[dict[str, dict[dt.date, float]]] = {"SPYM": {YESTERDAY: 100.0}}

    def test_an_only_account_short_a_price_fails_the_run(self) -> None:
        self.assertFalse(self.run_manual())
        self.assertEqual(self.current(), {})


class HistoryKeepsItsKey(ManualRun):
    """The gift is listed first here, above the fund the history is under."""

    config_body: str = f"[MANUAL]\naccounts =\n    {GIFT}\n    {FUND}\n"

    def test_a_line_added_above_does_not_start_a_second_account(self) -> None:
        self.store(key="SPYM - Kid Account", name="Kid Account")
        self.run_manual()

        self.assertEqual(self.current(), {"SPYM - Kid Account": 1300.0})


class AnAccountNoLineWritesIsNamed(ManualRun):
    def test_the_separate_account_it_replaced(self) -> None:
        self.store(key="GIFT - Kid Gift", name="Kid Gift")
        self.run_manual()
        stale = {row[2]: row[0] for row in self.db.get_accounts()}["Kid Gift"]

        self.assertIn("'Kid Gift'", self.said())
        self.assertIn(f"delete account {stale}", self.said())

    def test_the_second_account_two_lines_used_to_make(self) -> None:
        # Both share a display name, so only the id tells them apart.
        self.store(key="SPYM - Kid Account", name="Kid Account")
        self.store(key="GIFT - Kid Account", name="Kid Account")
        self.run_manual()
        ids = {key: account_id for account_id, key, _ in self.db.get_account_keys()}

        self.assertIn(f"delete account {ids['GIFT - Kid Account']}", self.said())
        self.assertNotIn(f"delete account {ids['SPYM - Kid Account']}", self.said())

    def test_nothing_is_said_when_every_account_has_a_line(self) -> None:
        self.run_manual()
        self.run_manual()

        self.assertEqual(self.said(), "")


class ALineThatWillNotParseIsNotALeftover(ManualRun):
    config_body: str = f"[MANUAL]\naccounts =\n    {FUND}\n    Typo | GIFT | two\n"

    def test_no_deletion_is_suggested(self) -> None:
        # The missing line may be the one that would not read, and deletion has
        # no undo.
        self.store(key="GIFT - Typo", name="Typo")
        self.run_manual()

        self.assertIn("Unreadable [MANUAL] line", self.said())
        self.assertNotIn("delete account", self.said())


class OneSymbolTwiceInOneAccountIsRefused(UserConfigMixin, unittest.TestCase):
    config_body: str = (
        f"[MANUAL]\naccounts =\n    {FUND}\n    Kid Account | spym | 12 | {TODAY}\n"
        f"    Other | SPYM | 1 | {TODAY}\n"
    )

    def test_it_is_not_added_up(self) -> None:
        # An updated count pasted under the old one, most likely. Adding them
        # would nearly double the account.
        held, refused = get_manual_accounts()

        self.assertEqual(
            [(h.name, h.units) for h in held], [("Kid Account", 10.0), ("Other", 1.0)]
        )
        self.assertEqual(refused, [f"Kid Account | spym | 12 | {TODAY}"])


if __name__ == "__main__":
    unittest.main()
