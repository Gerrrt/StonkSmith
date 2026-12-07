# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""An alert is posted once, says little on a lock screen, and never runs as code.

Three invariants, each the guard against a way a notification feature fails
quietly. **Once:** an alarm that repeats a standing condition every night is the
one that gets muted, and `docs/scheduling.md` opens by naming a muted alarm as
the failure the whole schedule exists to prevent. **Little:** a banner sits on
the lock screen and in Notification Center, so by default it carries no dollar
figure and no account name -- and account names here include beneficiaries'.
**Never code:** account names and tickers are broker-supplied text, and the
obvious `osascript -e 'display notification "..."'` splices them into an
AppleScript string literal, where a quote ends the literal and the rest runs.

The rules themselves reuse `totals_by_date`, `stale_accounts` and
`allocation_breakdown`, so what is pinned here is what this module adds on top:
which comparisons it makes, and what it refuses to report.
"""

import datetime as dt
import json
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from config_isolation import UserConfigMixin
from home_isolation import isolated_home_env
from keyring_isolation import MemoryKeyringMixin
from stonksmith.etc import alerts
from stonksmith.etc.alerts import Alert
from stonksmith.etc.broker_db import BrokerDatabase
from stonksmith.etc.config import AlertSettings, get_alerts
from stonksmith.etc.demo import seed_home, write_history
from stonksmith.etc.infrastructure import create_db_engine
from stonksmith.etc.portfolio import (
    CARRIED,
    OBSERVED,
    AccountRow,
    HoldingRow,
    NetWorthRow,
    Portfolio,
)
from stonksmith.etc.records import AccountIdentity
from stonksmith.etc.stonksmithdb import STATE_ONLY_COMMANDS, StonkSmithDBMenu

TODAY = dt.date(2026, 12, 5)


def survey(home: Path) -> dict[str, tuple[int, bytes]]:
    """Every file under the home, with its modification time and contents."""

    return {
        str(path.relative_to(home)): (path.stat().st_mtime_ns, path.read_bytes())
        for path in sorted(home.rglob("*"))
        if path.is_file()
    }


def mark(account: str, date: str, value: float, basis: str = OBSERVED) -> NetWorthRow:
    return NetWorthRow(
        broker="snaptrade",
        source="Schwab",
        account=account,
        account_key=account,
        date=date,
        value=value,
        basis=basis,
    )


def position(
    price: float,
    scraped_at: str,
    units: float = 10.0,
    symbol: str = "VTI",
    account: str = "Beneficiary A 529",
) -> HoldingRow:
    return HoldingRow(
        broker="snaptrade",
        source="Schwab",
        account=account,
        account_key="ACC-1",
        symbol=symbol,
        units=units,
        price=price,
        value=price * units,
        scraped_at=scraped_at,
    )


class PortfolioMoveTests(unittest.TestCase):
    def test_a_move_past_the_threshold_is_reported(self) -> None:
        found = alerts.portfolio_move(
            series=[
                mark("A", "2026-12-03", 100_000.0),
                mark("A", "2026-12-04", 96_000.0),
            ],
            threshold=3.0,
            details=False,
        )

        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].key, "move:portfolio:2026-12-04")
        self.assertIn("down 4.0%", found[0].summary)

    def test_a_move_inside_the_threshold_is_not(self) -> None:
        found = alerts.portfolio_move(
            series=[
                mark("A", "2026-12-03", 100_000.0),
                mark("A", "2026-12-04", 98_000.0),
            ],
            threshold=3.0,
            details=False,
        )

        self.assertEqual(found, [])

    def test_zero_turns_the_rule_off(self) -> None:
        found = alerts.portfolio_move(
            series=[mark("A", "2026-12-03", 100.0), mark("A", "2026-12-04", 1.0)],
            threshold=0.0,
            details=False,
        )

        self.assertEqual(found, [])

    def test_a_carried_account_is_not_read_as_a_fall(self) -> None:
        # The reason this is on the series axis. B did not run on the 4th, so a
        # per-snapshot sum would have the portfolio lose half its value; the
        # series carries B, and the total moved by A's 1% alone.
        series = [
            mark("A", "2026-12-03", 50_000.0),
            mark("B", "2026-12-03", 50_000.0),
            mark("A", "2026-12-04", 50_500.0),
            mark("B", "2026-12-04", 50_000.0, basis=CARRIED),
        ]

        self.assertEqual(
            alerts.portfolio_move(series=series, threshold=1.0, details=False), []
        )

    def test_the_detail_says_how_much_was_read(self) -> None:
        series = [
            mark("A", "2026-12-03", 50_000.0),
            mark("B", "2026-12-03", 50_000.0),
            mark("A", "2026-12-04", 40_000.0),
            mark("B", "2026-12-04", 50_000.0, basis=CARRIED),
        ]
        (found,) = alerts.portfolio_move(series=series, threshold=3.0, details=False)

        self.assertIn("1 of 2 accounts read on 2026-12-04", found.detail)

    def test_an_account_past_its_carry_is_not_a_fall(self) -> None:
        # The series drops an account once its thirty-day carry runs out, so
        # the two dates' full totals cover different accounts. Two unchanged
        # $50,000 accounts read as "down 50%" until only the shared ones count.
        series = [
            mark("A", "2026-12-03", 50_000.0),
            mark("B", "2026-12-03", 50_000.0, basis=CARRIED),
            mark("A", "2026-12-04", 50_000.0),
        ]

        self.assertEqual(
            alerts.portfolio_move(series=series, threshold=3.0, details=False), []
        )

    def test_a_new_account_is_not_a_rise(self) -> None:
        series = [
            mark("A", "2026-12-03", 50_000.0),
            mark("A", "2026-12-04", 50_000.0),
            mark("B", "2026-12-04", 50_000.0),
        ]

        self.assertEqual(
            alerts.portfolio_move(series=series, threshold=3.0, details=False), []
        )


class PositionMoveTests(unittest.TestCase):
    def test_a_price_move_past_the_threshold_is_reported(self) -> None:
        found = alerts.position_moves(
            history=[
                position(price=100.0, scraped_at="2026-12-03 18:30:00"),
                position(price=88.0, scraped_at="2026-12-04 18:30:00"),
            ],
            threshold=10.0,
            details=False,
        )

        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].summary, "VTI down 12.0%")

    def test_buying_more_is_not_the_fund_jumping(self) -> None:
        # Value tripled because units did. A value rule would report this as a
        # 200% move; the price did not move at all.
        found = alerts.position_moves(
            history=[
                position(price=100.0, units=10.0, scraped_at="2026-12-03 18:30:00"),
                position(price=100.0, units=30.0, scraped_at="2026-12-04 18:30:00"),
            ],
            threshold=10.0,
            details=False,
        )

        self.assertEqual(found, [])

    def test_only_the_latest_two_readings_count(self) -> None:
        # A fall three readings ago is old news, and was posted when it happened.
        found = alerts.position_moves(
            history=[
                position(price=200.0, scraped_at="2026-12-02 18:30:00"),
                position(price=100.0, scraped_at="2026-12-03 18:30:00"),
                position(price=101.0, scraped_at="2026-12-04 18:30:00"),
            ],
            threshold=10.0,
            details=False,
        )

        self.assertEqual(found, [])


class StaleAndDriftTests(UserConfigMixin, unittest.TestCase):
    def test_a_stale_account_keeps_one_key_as_it_ages(self) -> None:
        # Keyed on the account, not the age: the hold has to recognise the 12th
        # day stale as the same condition as the 11th.
        holds = Portfolio(
            accounts=(
                AccountRow(
                    broker="tsp",
                    source="tsp",
                    account="TSP",
                    account_key="T-1",
                    as_of="2026-11-01",
                ),
            )
        )
        first = alerts.stale(portfolio=holds, today=TODAY, days=7, details=False)
        later = alerts.stale(
            portfolio=holds, today=TODAY + dt.timedelta(days=1), days=7, details=False
        )

        self.assertEqual([a.key for a in first], [a.key for a in later])
        self.assertEqual(first[0].key, "stale:tsp:T-1")

    def test_drift_reports_only_outside_the_band(self) -> None:
        holdings = [
            position(price=70.0, scraped_at="x", units=1.0, symbol="VTI"),
            position(price=30.0, scraped_at="x", units=1.0, symbol="BND"),
        ]
        found = alerts.drift(
            holdings=holdings,
            classes={"VTI": "US Stock", "BND": "Bond"},
            targets={"US Stock": 60.0, "Bond": 40.0},
            band=5.0,
        )

        self.assertEqual(
            sorted(a.key for a in found), ["drift:Bond:under", "drift:US Stock:over"]
        )

        quiet = alerts.drift(
            holdings=holdings,
            classes={"VTI": "US Stock", "BND": "Bond"},
            targets={"US Stock": 60.0, "Bond": 40.0},
            band=10.0,
        )
        self.assertEqual(quiet, [])

    def test_no_targets_means_no_drift(self) -> None:
        self.assertEqual(
            alerts.drift(
                holdings=[position(price=1.0, scraped_at="x")],
                classes={"VTI": "US Stock"},
                targets={},
                band=5.0,
            ),
            [],
        )

    def test_evaluate_skips_drift_when_switched_off(self) -> None:
        holdings = (position(price=1.0, scraped_at="x", units=1.0),)
        allocation = ({"VTI": "US Stock"}, {"US Stock": 50.0, "Bond": 50.0}, 5.0)

        on = alerts.evaluate(
            portfolio=Portfolio(holdings=holdings),
            settings=AlertSettings(),
            today=TODAY,
            allocation=allocation,
        )
        off = alerts.evaluate(
            portfolio=Portfolio(holdings=holdings),
            settings=AlertSettings(drift=False),
            today=TODAY,
            allocation=allocation,
        )

        self.assertTrue(any(a.kind == "drift" for a in on))
        self.assertFalse(any(a.kind == "drift" for a in off))

    def test_a_sold_position_stops_alerting(self) -> None:
        # The history keeps every position ever held. A fund sold after a fall
        # has the same last two readings forever, so the same key, and the hold
        # would repost the fall every window for as long as the history lasts.
        history = (
            position(price=100.0, scraped_at="2026-12-03 18:30:00"),
            position(price=50.0, scraped_at="2026-12-04 18:30:00"),
        )
        sold = alerts.evaluate(
            portfolio=Portfolio(holdings=(), holdings_history=history),
            settings=AlertSettings(),
            today=TODAY,
        )
        held = alerts.evaluate(
            portfolio=Portfolio(holdings=history[-1:], holdings_history=history),
            settings=AlertSettings(),
            today=TODAY,
        )

        self.assertFalse(any(a.kind == "position" for a in sold))
        self.assertTrue(any(a.kind == "position" for a in held))

    def test_no_drift_over_a_partial_portfolio(self) -> None:
        # A broker that would not open takes its holdings with it, so what is
        # left reads as all one class. The unreadable alert says why instead.
        holdings = (position(price=1.0, scraped_at="x", units=1.0),)
        found = alerts.evaluate(
            portfolio=Portfolio(holdings=holdings, unreadable=(("bonds", "locked"),)),
            settings=AlertSettings(),
            today=TODAY,
            allocation=({"VTI": "US Stock"}, {"US Stock": 50.0, "Bond": 50.0}, 5.0),
        )

        self.assertEqual([a.kind for a in found], ["unreadable"])

    def test_an_unreadable_database_is_an_alert(self) -> None:
        found = alerts.evaluate(
            portfolio=Portfolio(unreadable=(("ally", "file is not a database"),)),
            settings=AlertSettings(),
            today=TODAY,
        )

        self.assertEqual([a.key for a in found], ["unreadable:ally"])


def counted(
    units_as_of: str | None,
    account_key: str = "ALLY-1",
    broker: str = "ally",
    symbol: str = "VTI",
) -> HoldingRow:
    return HoldingRow(
        broker=broker,
        source="Ally",
        account="Individual",
        account_key=account_key,
        symbol=symbol,
        units=10.0,
        price=100.0,
        value=1_000.0,
        as_of=TODAY.isoformat(),
        scraped_at="2026-12-05 18:45:00",
        units_as_of=units_as_of,
    )


class UnconfirmedUnitsTests(unittest.TestCase):
    """Ally's nightly run is fresh by As Of and stale by units; only this sees it."""

    def test_an_old_count_asks_for_a_sign_in(self) -> None:
        found = alerts.unconfirmed_units(
            holdings=[counted("2026-10-01 20:40:18")],
            today=TODAY,
            days=30,
            details=False,
        )

        self.assertEqual([a.key for a in found], ["units:ally:ALLY-1"])
        self.assertEqual(found[0].kind, "units")
        self.assertIn("2026-10-01, 65 days ago", found[0].detail)
        self.assertIn("--manual-login", found[0].detail)
        # The lock screen gets neither the account name nor the date.
        self.assertNotIn("Individual", found[0].summary)
        self.assertNotIn("2026-10-01", found[0].summary)

    def test_a_count_inside_the_window_is_quiet(self) -> None:
        self.assertEqual(
            alerts.unconfirmed_units(
                holdings=[counted("2026-11-20 09:00:00")],
                today=TODAY,
                days=30,
                details=False,
            ),
            [],
        )

    def test_the_newest_count_in_the_account_decides(self) -> None:
        # A fund bought at the last sign-in is as fresh as the account.
        holdings = [
            counted("2026-06-01 10:00:00", symbol="VTI"),
            counted("2026-12-01 10:00:00", symbol="BND"),
        ]

        self.assertEqual(
            alerts.unconfirmed_units(
                holdings=holdings, today=TODAY, days=30, details=False
            ),
            [],
        )

    def test_the_key_holds_as_the_count_ages(self) -> None:
        first = alerts.unconfirmed_units(
            holdings=[counted("2026-10-01")], today=TODAY, days=30, details=False
        )
        later = alerts.unconfirmed_units(
            holdings=[counted("2026-10-01")],
            today=TODAY + dt.timedelta(days=9),
            days=30,
            details=False,
        )

        self.assertEqual([a.key for a in first], [a.key for a in later])
        self.assertEqual(first[0].summary, later[0].summary)

    def test_brokers_that_count_for_themselves_are_left_alone(self) -> None:
        # Manual and TSP counts are typed into config and accrue deposits on
        # their own; an unfunded account would otherwise post forever.
        holdings = [
            counted("2025-01-01", broker="manual", account_key="M-1"),
            counted("2025-01-01", broker="tsp", account_key="T-1"),
            counted("2025-01-01", broker="snaptrade", account_key="S-1"),
        ]

        self.assertEqual(
            alerts.unconfirmed_units(
                holdings=holdings, today=TODAY, days=30, details=False
            ),
            [],
        )

    def test_no_stamp_or_an_unreadable_one_is_not_a_failure(self) -> None:
        holdings = [
            counted(None, account_key="A"),
            counted("", account_key="B"),
            counted("last Tuesday", account_key="C"),
        ]

        self.assertEqual(
            alerts.unconfirmed_units(
                holdings=holdings, today=TODAY, days=30, details=False
            ),
            [],
        )

    def test_zero_days_switches_it_off(self) -> None:
        self.assertEqual(
            alerts.unconfirmed_units(
                holdings=[counted("2020-01-01")], today=TODAY, days=0, details=False
            ),
            [],
        )

    def test_details_names_the_account(self) -> None:
        found = alerts.unconfirmed_units(
            holdings=[counted("2026-10-01")], today=TODAY, days=30, details=True
        )

        self.assertIn("Individual", found[0].summary)

    def test_evaluate_reports_it_by_default(self) -> None:
        found = alerts.evaluate(
            portfolio=Portfolio(holdings=(counted("2026-10-01"),)),
            settings=AlertSettings(),
            today=TODAY,
        )

        self.assertIn("units:ally:ALLY-1", [a.key for a in found])

        quiet = alerts.evaluate(
            portfolio=Portfolio(holdings=(counted("2026-10-01"),)),
            settings=AlertSettings(units_days=0),
            today=TODAY,
        )

        self.assertNotIn("units:ally:ALLY-1", [a.key for a in quiet])


class SayLittleTests(unittest.TestCase):
    """The lock screen gets the percentage, the log gets the rest."""

    def test_no_amount_or_account_name_by_default(self) -> None:
        (move,) = alerts.portfolio_move(
            series=[
                mark("A", "2026-12-03", 100_000.0),
                mark("A", "2026-12-04", 90_000.0),
            ],
            threshold=3.0,
            details=False,
        )
        (held,) = alerts.position_moves(
            history=[
                position(price=100.0, scraped_at="2026-12-03"),
                position(price=50.0, scraped_at="2026-12-04"),
            ],
            threshold=10.0,
            details=False,
        )
        (stale,) = alerts.stale(
            portfolio=Portfolio(
                accounts=(
                    AccountRow(
                        broker="schwab529plan",
                        source="Schwab",
                        account="Beneficiary A 529",
                        account_key="K",
                        as_of=None,
                    ),
                )
            ),
            today=TODAY,
            days=7,
            details=False,
        )

        for alert in (move, held, stale):
            with self.subTest(kind=alert.kind):
                self.assertNotIn("$", alert.summary)
                self.assertNotIn("Beneficiary", alert.summary)

        # And the log still has it, or the redaction would cost the record.
        self.assertIn("$10,000.00", move.detail)
        self.assertIn("Beneficiary A 529", held.detail)
        self.assertIn("Beneficiary A 529", stale.detail)

    def test_show_details_puts_them_back(self) -> None:
        (move,) = alerts.portfolio_move(
            series=[
                mark("A", "2026-12-03", 100_000.0),
                mark("A", "2026-12-04", 90_000.0),
            ],
            threshold=3.0,
            details=True,
        )

        self.assertIn("$10,000.00", move.summary)

    def test_many_alerts_make_one_bounded_body(self) -> None:
        many = [
            Alert(
                key=str(n), kind="drift", detail="", summary=f"Class {n} 9.9 pts over"
            )
            for n in range(40)
        ]
        text = alerts.body(alerts=many)

        self.assertLessEqual(len(text), alerts.BODY_LIMIT)
        self.assertRegex(text, r"\(\+\d+ more\)$")


def alert(key: str) -> Alert:
    return Alert(key=key, kind="stale", detail=key, summary=key)


class PostOnceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "alerts.json"

    def test_a_posted_alert_is_held_inside_the_window(self) -> None:
        posted = {"a": "2026-12-01"}

        self.assertEqual(
            alerts.due(alerts=[alert("a")], posted=posted, today=TODAY, repeat_days=7),
            [],
        )

    def test_it_posts_again_once_the_window_passes(self) -> None:
        posted = {"a": "2026-11-28"}

        self.assertEqual(
            alerts.due(alerts=[alert("a")], posted=posted, today=TODAY, repeat_days=7),
            [alert("a")],
        )

    def test_zero_repeat_days_never_holds(self) -> None:
        posted = {"a": TODAY.isoformat()}

        self.assertEqual(
            alerts.due(alerts=[alert("a")], posted=posted, today=TODAY, repeat_days=0),
            [alert("a")],
        )

    def test_a_cleared_condition_is_forgotten(self) -> None:
        # So its return is news. Kept, it would hold the return for the rest of
        # the window -- exactly the night worth posting.
        self.path.write_text(
            json.dumps({"default": {"still": "2026-12-01", "cleared": "2026-12-01"}})
        )
        alerts.remember(
            path=self.path,
            workspace="default",
            alerts=[alert("still")],
            sent=[],
            today=TODAY,
        )

        self.assertEqual(
            alerts.read_posted(path=self.path, workspace="default"),
            {"still": "2026-12-01"},
        )

    def test_an_incomplete_read_forgets_nothing(self) -> None:
        # With a database unreadable, an alert missing today was not evaluated
        # rather than cleared. Forgetting it reposts it inside the window the
        # night that database opens again.
        self.path.write_text(json.dumps({"default": {"stale:tsp:T-1": "2026-12-01"}}))
        alerts.remember(
            path=self.path,
            workspace="default",
            alerts=[alert("unreadable:tsp")],
            sent=[alert("unreadable:tsp")],
            today=TODAY,
            complete=False,
        )

        self.assertEqual(
            alerts.read_posted(path=self.path, workspace="default"),
            {"stale:tsp:T-1": "2026-12-01", "unreadable:tsp": TODAY.isoformat()},
        )

    def test_one_workspace_neither_holds_nor_clears_another(self) -> None:
        # The keys name no workspace -- move:portfolio:<date> is the same
        # string in both -- so a shared table let one portfolio's banner hold
        # the other's, and a quiet run in one cleared the other's holds.
        alerts.remember(
            path=self.path,
            workspace="family",
            alerts=[alert("move:portfolio:2026-12-04")],
            sent=[alert("move:portfolio:2026-12-04")],
            today=TODAY,
        )
        alerts.remember(
            path=self.path, workspace="default", alerts=[], sent=[], today=TODAY
        )

        self.assertEqual(alerts.read_posted(path=self.path, workspace="default"), {})
        self.assertEqual(
            alerts.read_posted(path=self.path, workspace="family"),
            {"move:portfolio:2026-12-04": TODAY.isoformat()},
        )

    def test_what_was_sent_is_stamped_today(self) -> None:
        alerts.remember(
            path=self.path,
            workspace="default",
            alerts=[alert("a")],
            sent=[alert("a")],
            today=TODAY,
        )

        self.assertEqual(
            alerts.read_posted(path=self.path, workspace="default"),
            {"a": TODAY.isoformat()},
        )

    def test_the_state_file_is_owner_only(self) -> None:
        alerts.remember(
            path=self.path,
            workspace="default",
            alerts=[alert("a")],
            sent=[alert("a")],
            today=TODAY,
        )

        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

    def test_the_save_leaves_no_scratch_file(self) -> None:
        # Written beside and renamed over, so the directory ends with the one
        # file -- a half-written one would read as nothing posted.
        alerts.remember(
            path=self.path,
            workspace="default",
            alerts=[alert("a")],
            sent=[alert("a")],
            today=TODAY,
        )

        self.assertEqual(
            sorted(p.name for p in self.path.parent.iterdir()), ["alerts.json"]
        )

    def test_the_lock_excludes_a_second_run(self) -> None:
        import fcntl
        import os

        with alerts.locked(path=self.path):
            lock = self.path.with_suffix(".lock")
            self.assertEqual(stat.S_IMODE(lock.stat().st_mode), 0o600)
            other = os.open(lock, os.O_RDWR)
            self.addCleanup(os.close, other)

            with self.assertRaises(BlockingIOError):
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)

        # Released on the way out, so the next run gets it.
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_a_corrupt_state_file_holds_nothing(self) -> None:
        # The cost of reading it as empty is one repeat banner. The cost of the
        # opposite is silence.
        for text in ("{not json", "[1, 2]", "", '{"default": [1]}'):
            with self.subTest(text=text):
                self.path.write_text(text)
                self.assertEqual(
                    alerts.read_posted(path=self.path, workspace="default"), {}
                )

        self.path.write_text(json.dumps({"default": {"a": "not a date"}}))
        self.assertEqual(
            alerts.due(
                alerts=[alert("a")],
                posted=alerts.read_posted(path=self.path, workspace="default"),
                today=TODAY,
                repeat_days=7,
            ),
            [alert("a")],
        )


class NeverCodeTests(unittest.TestCase):
    """What osascript is handed."""

    def test_the_text_is_an_argument_and_never_the_script(self) -> None:
        hostile = 'x" & (do shell script "touch /tmp/pwned") & "'

        with patch.object(
            alerts.subprocess, "run", return_value=MagicMock(returncode=0)
        ) as run:
            self.assertIsNone(alerts.post(binary="/usr/bin/osascript", text=hostile))

        argv = run.call_args.args[0]
        script = [argv[i + 1] for i, word in enumerate(argv) if word == "-e"]

        self.assertEqual(tuple(script), alerts.NOTIFY_SCRIPT)
        self.assertEqual(argv[-2:], [alerts.TITLE, hostile])
        self.assertFalse(any(hostile in line for line in script))
        self.assertNotIn("shell", run.call_args.kwargs)

    def test_a_failed_post_says_why(self) -> None:
        failed = MagicMock(returncode=1, stderr="execution error: not allowed\n")

        with patch.object(alerts.subprocess, "run", return_value=failed):
            self.assertEqual(
                alerts.post(binary="/usr/bin/osascript", text="t"),
                "execution error: not allowed",
            )

        with patch.object(alerts.subprocess, "run", side_effect=OSError("gone")):
            self.assertEqual(alerts.post(binary="/usr/bin/osascript", text="t"), "gone")

    def test_only_a_mac_has_a_channel(self) -> None:
        with patch.object(alerts.sys, "platform", "linux"):
            self.assertIsNone(alerts.channel(asked="auto"))

        with (
            patch.object(alerts.sys, "platform", "darwin"),
            patch.object(alerts.shutil, "which", return_value="/usr/bin/osascript"),
        ):
            self.assertEqual(alerts.channel(asked="auto"), "/usr/bin/osascript")
            self.assertIsNone(alerts.channel(asked="none"))


class SettingsTests(UserConfigMixin, unittest.TestCase):
    config_body = (
        "[ALERTS]\n"
        "portfolio_move = lots\n"
        "position_move = 250\n"
        "stale_days = 14\n"
        "units_days = 45\n"
        "drift = maybe\n"
        "notify = pager\n"
        "show_details = yes\n"
    )

    def test_one_bad_value_costs_that_value_and_is_named(self) -> None:
        settings, refused = get_alerts()

        self.assertEqual(settings.portfolio_move, 3.0)
        self.assertEqual(settings.position_move, 10.0)
        self.assertEqual(settings.stale_days, 14)
        self.assertEqual(settings.units_days, 45)
        self.assertTrue(settings.drift)
        self.assertEqual(settings.notify, "auto")
        self.assertTrue(settings.show_details)
        self.assertEqual(
            [problem.split()[0] for problem in refused],
            ["notify", "portfolio_move", "position_move", "drift"],
        )


class DefaultSettingsTests(UserConfigMixin, unittest.TestCase):
    def test_the_shipped_defaults_are_the_dataclass_defaults(self) -> None:
        # Two places state the defaults; this keeps them one answer.
        self.assertEqual(get_alerts(), (AlertSettings(), []))


class ShellTests(UserConfigMixin, MemoryKeyringMixin, unittest.TestCase):
    """The command: what it prints, what it records, and what it exits with."""

    def setUp(self) -> None:
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "default").mkdir()
        self.state = self.root / "alerts.json"

    def _write(self, broker: str, as_of: str | None) -> None:
        db = BrokerDatabase(
            db_engine=create_db_engine(db_path=self.root / "default" / f"{broker}.db"),
            broker=broker,
        )
        db.save_snapshot(
            account=AccountIdentity(
                account_key="ACC-1", display_name="ACC-1", kind="INVESTMENT"
            ),
            scraped_at="2026-08-11 09:00:00",
            as_of=as_of,
            value=100.0,
            currency="USD",
            holdings=[],
            transactions=[],
        )
        db.shutdown_db()

    def _run(
        self, line: str = "", binary: str | None = None, outcome: str | None = None
    ) -> tuple[bool, str, MagicMock]:
        shell = StonkSmithDBMenu.__new__(StonkSmithDBMenu)
        shell.workspace = "default"
        shell.failed = False
        printed: list[str] = []
        posting = MagicMock(return_value=outcome)

        with (
            patch("stonksmith.etc.portfolio.workspace_dir", str(object=self.root)),
            patch("stonksmith.etc.paths.alerts_path", self.state),
            patch.object(alerts, "channel", return_value=binary),
            patch.object(alerts, "post", posting),
            patch(
                "builtins.print",
                side_effect=lambda *a: printed.append(" ".join(map(str, a))),
            ),
        ):
            shell.do_alerts(line)

        return shell.failed, "\n".join(printed), posting

    def test_a_stale_account_posts_once_then_holds(self) -> None:
        self._write(broker="tsp", as_of="2026-01-31")

        failed, output, posting = self._run(binary="/usr/bin/osascript")
        self.assertFalse(failed, output)
        self.assertEqual(posting.call_count, 1)
        self.assertIn("1 alerts, 1 new", output)

        _, output, posting = self._run(binary="/usr/bin/osascript")
        posting.assert_not_called()
        self.assertIn("posted already; held", output)
        self.assertIn("1 alerts, 0 new", output)

    def test_a_failed_post_is_not_held(self) -> None:
        # Recording it would hold, for repeat_days, a banner nobody saw.
        self._write(broker="tsp", as_of="2026-01-31")

        failed, _, posting = self._run(
            binary="/usr/bin/osascript", outcome="not allowed"
        )
        self.assertTrue(failed)
        self.assertEqual(posting.call_count, 1)

        _, output, posting = self._run(binary="/usr/bin/osascript")
        self.assertEqual(posting.call_count, 1)
        self.assertIn("1 alerts, 1 new", output)

    def test_a_required_channel_that_is_missing_stamps_nothing(self) -> None:
        # notify = macos and no osascript: printed, failed, and still due, so
        # the banner it could not post goes out as soon as the channel returns.
        self._write(broker="tsp", as_of="2026-01-31")

        with patch(
            "stonksmith.etc.config.get_alerts",
            return_value=(AlertSettings(notify="macos"), []),
        ):
            failed, _, posting = self._run()

        self.assertTrue(failed)
        posting.assert_not_called()
        self.assertEqual(alerts.read_posted(path=self.state, workspace="default"), {})

    def test_peek_records_nothing(self) -> None:
        self._write(broker="tsp", as_of="2026-01-31")

        _, output, posting = self._run(line="peek", binary="/usr/bin/osascript")

        posting.assert_not_called()
        self.assertFalse(self.state.exists())
        self.assertIn("this was a peek", output)

    def test_no_channel_prints_and_still_records(self) -> None:
        self._write(broker="tsp", as_of="2026-01-31")

        failed, output, _ = self._run()

        self.assertFalse(failed)
        self.assertIn("Not posted (no notification channel)", output)
        self.assertTrue(self.state.exists())

    def test_a_quiet_workspace_still_says_it_ran(self) -> None:
        self._write(broker="tsp", as_of=dt.datetime.now(tz=dt.UTC).date().isoformat())

        failed, output, posting = self._run(binary="/usr/bin/osascript")

        self.assertFalse(failed)
        posting.assert_not_called()
        self.assertIn("0 alerts, 0 new", output)

    def test_an_unreadable_database_fails_the_run(self) -> None:
        (self.root / "default" / "ally.db").write_text("not a database")

        failed, output, _ = self._run()

        self.assertTrue(failed)
        self.assertIn("ally", output)

    def test_a_failed_post_fails_the_run(self) -> None:
        self._write(broker="tsp", as_of="2026-01-31")
        shell = StonkSmithDBMenu.__new__(StonkSmithDBMenu)
        shell.failed = False

        with (
            patch.object(alerts, "post", return_value="not allowed"),
            patch("builtins.print"),
        ):
            shell._post(binary="/usr/bin/osascript", text="t")

        self.assertTrue(shell.failed)

    def test_test_posts_without_reading_anything(self) -> None:
        failed, _, posting = self._run(line="test", binary="/usr/bin/osascript")

        self.assertFalse(failed)
        self.assertEqual(posting.call_count, 1)
        self.assertFalse(self.state.exists())

    def test_an_unknown_word_is_refused(self) -> None:
        failed, output, posting = self._run(line="peak", binary="/usr/bin/osascript")

        self.assertTrue(failed)
        posting.assert_not_called()
        self.assertIn("Not something alerts understands", output)


class RefusedTargetsTests(UserConfigMixin, unittest.TestCase):
    config_body = (
        "[ALLOCATION]\n"
        "asset_classes =\n    VTI = US Stock\n"
        "targets =\n    US Stock = 60\n    Bond = forty\n"
    )

    def test_a_refused_target_is_said_not_dropped(self) -> None:
        # A refused line is a class the drift rule silently stops watching.
        shell = StonkSmithDBMenu.__new__(StonkSmithDBMenu)
        shell.workspace = "default"
        shell.failed = False
        printed: list[str] = []

        with (
            patch("stonksmith.etc.portfolio.read_workspace", return_value=Portfolio()),
            patch(
                "builtins.print",
                side_effect=lambda *a: printed.append(" ".join(map(str, a))),
            ),
        ):
            shell._raised(settings=AlertSettings(), today=TODAY)

        self.assertTrue(any("Bond = forty" in line for line in printed), printed)


class StartupTests(unittest.TestCase):
    """`alerts` starts like a read: no setup, no config rewrite."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name)
        today = dt.datetime.now(tz=dt.UTC).date()
        seed_home(home=self.home, through=today)
        write_history(
            workspace=self.home / ".stonksmith" / "workspaces" / "default",
            through=today,
        )
        conf = self.home / ".stonksmith" / "stonksmith.conf"
        # A comment, and a backfillable option removed, so a config rewrite
        # through configparser would show.
        lines = [
            line
            for line in conf.read_text().splitlines()
            if not line.startswith("open_browser")
        ]
        conf.write_text("# the operator's own note\n" + "\n".join(lines) + "\n")

    def _changed_by(self, *words: str) -> list[str]:
        before = survey(self.home)
        done = subprocess.run(
            [sys.executable, "-m", "stonksmith.etc.stonksmithdb", "alerts", *words],
            env={**isolated_home_env(str(self.home)), "PATH": ""},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        after = survey(self.home)

        return sorted(
            name
            for name in before.keys() | after.keys()
            if before.get(name) != after.get(name)
        )

    def test_peek_and_test_change_no_file(self) -> None:
        self.assertIn("alerts", STATE_ONLY_COMMANDS)

        for word in ("peek", "test"):
            with self.subTest(word=word):
                self.assertEqual(self._changed_by(word), [])

    def test_a_real_run_writes_its_state_and_nothing_else(self) -> None:
        self.assertEqual(
            self._changed_by(), [".stonksmith/alerts.json", ".stonksmith/alerts.lock"]
        )


class InsistOnMacTests(UserConfigMixin, unittest.TestCase):
    config_body = "[ALERTS]\nnotify = macos\n"

    def test_macos_without_osascript_fails(self) -> None:
        shell = StonkSmithDBMenu.__new__(StonkSmithDBMenu)
        shell.workspace = "default"
        shell.failed = False

        with (
            patch.object(alerts, "channel", return_value=None),
            patch("builtins.print"),
        ):
            shell.do_alerts("test")

        self.assertTrue(shell.failed)


if __name__ == "__main__":
    unittest.main()
