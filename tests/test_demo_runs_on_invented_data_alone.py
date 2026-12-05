# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""The demo runs every read-only command against an invented household, and only that.

`stonksmith-demo` is what someone evaluating the project runs first, so the two
ways it can fail are both expensive. It can break quietly -- a command that
exits 1 on the invented data, which would show a visitor a failure on their
first look. Or it can leak -- read the operator's own ~/.stonksmith because
one path was resolved before HOME moved, which would put real figures on the
screen of whoever runs it. tests/test_suite_does_not_touch_home.py catches the
write half of the second; this pins that the run is complete, succeeds, and
lands everything inside the directory it was given.
"""

import datetime as dt
import io
import re
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from config_isolation import UserConfigMixin
from stonksmith.etc.demo import ACCOUNTS, HISTORY_DAYS, Career, main, seed_home
from stonksmith.helpers.retirement import Promotion, grade_on


class TheDemo(UserConfigMixin, unittest.TestCase):
    def setUp(self) -> None:
        # read_workspace() reaches get_config(), which rewrites whatever config
        # it finds; this keeps that the test's own.
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name) / "demo"

    def test_every_step_succeeds_and_stays_inside_its_directory(self) -> None:
        # The child processes print straight to the inherited descriptor, so
        # only the parent's own lines are captured here; the exit code is what
        # says the children succeeded.
        captured = io.StringIO()

        with redirect_stdout(captured):
            status = main(["--out", str(self.home)])

        self.assertEqual(status, 0, captured.getvalue())

        reports = list((self.home / ".stonksmith" / "reports").glob("*.html"))
        self.assertEqual(len(reports), 1)
        self.assertIn(str(self.home), captured.getvalue())

        databases = {
            p.stem
            for p in (self.home / ".stonksmith" / "workspaces" / "default").glob("*.db")
        }
        self.assertLessEqual({a.broker for a in ACCOUNTS}, databases)

    def test_seeding_writes_a_snapshot_a_day_for_every_account(self) -> None:
        from stonksmith.etc.portfolio import read_workspace

        today = dt.datetime.now(tz=dt.UTC).date()
        seed_home(home=self.home, through=today)

        portfolio = read_workspace(
            workspace="default",
            root=self.home / ".stonksmith" / "workspaces",
            with_history=True,
        )

        self.assertEqual(len(portfolio.accounts), len(ACCOUNTS))
        self.assertTrue(
            all(row.as_of == today.isoformat() for row in portfolio.accounts)
        )
        self.assertGreaterEqual(
            len({row.observed_on for row in portfolio.net_worth}), HISTORY_DAYS
        )

    def test_a_real_stonksmith_home_is_refused(self) -> None:
        real = self.home / ".stonksmith"
        real.mkdir(parents=True)
        (real / "stonksmith.conf").write_text("[STONKSMITH]\nworkspace = default\n")
        captured = io.StringIO()

        with redirect_stdout(captured):
            status = main(["--out", str(self.home)])

        self.assertEqual(status, 1)
        self.assertIn("did not build", captured.getvalue())
        self.assertEqual(sorted(p.name for p in real.iterdir()), ["stonksmith.conf"])

    def test_a_home_the_demo_once_built_is_refused_once_replaced(self) -> None:
        # Deleting the demo's state and setting StonkSmith up for real in the
        # same place must take the demo's permission to delete it with it.
        seed_home(home=self.home, through=dt.date(2020, 1, 1))
        shutil.rmtree(self.home / ".stonksmith")
        real = self.home / ".stonksmith"
        real.mkdir()
        (real / "stonksmith.conf").write_text("[STONKSMITH]\nworkspace = default\n")
        captured = io.StringIO()

        with redirect_stdout(captured):
            status = main(["--out", str(self.home)])

        self.assertEqual(status, 1)
        self.assertEqual(sorted(p.name for p in real.iterdir()), ["stonksmith.conf"])

    def test_the_real_home_is_refused_even_when_marked(self) -> None:
        seed_home(home=self.home, through=dt.date(2020, 1, 1))
        captured = io.StringIO()

        with (
            mock.patch.object(Path, "home", return_value=self.home),
            redirect_stdout(captured),
        ):
            status = main(["--out", str(self.home)])

        self.assertEqual(status, 1)
        self.assertIn("home directory", captured.getvalue())
        self.assertTrue((self.home / ".stonksmith" / "stonksmith.conf").exists())

    def test_a_rerun_starts_its_own_directory_over(self) -> None:
        # A rerun on the same --out must not inherit the last run's state: a
        # config whose career dates were relative to an earlier day, or today's
        # snapshots and brief baseline, which leave both briefs with no news.
        seed_home(home=self.home, through=dt.date(2020, 1, 1))
        conf = self.home / ".stonksmith" / "stonksmith.conf"
        # An earlier run's career, now past: retirement refuses a date gone by.
        conf.write_text(
            re.sub(r"retire_on = \S+", "retire_on = 2020-01-01", conf.read_text())
        )
        beside = self.home / "notes.txt"
        beside.write_text("not the demo's")
        captured = io.StringIO()

        with redirect_stdout(captured):
            status = main(["--out", str(self.home)])

        self.assertEqual(status, 0, captured.getvalue())
        self.assertNotIn("2020-01-01", conf.read_text())
        self.assertTrue(beside.exists())

        # The closing line names what the demo wrote, never the whole --out
        # directory, which here holds a file of someone else's.
        last = captured.getvalue().strip().splitlines()[-1]
        self.assertIn(str(self.home / ".stonksmith"), last)
        self.assertNotIn(f"Delete {self.home} ", last)

    def test_the_career_is_coherent_whenever_the_demo_runs(self) -> None:
        for today in (dt.date(2026, 12, 5), dt.date(2027, 6, 2), dt.date(2041, 2, 28)):
            with self.subTest(today=today):
                career = Career.around(today=today)
                promotions = [
                    Promotion(grade="W-3", effective=career.w3),
                    Promotion(grade="W-4", effective=career.w4),
                ]

                self.assertEqual(
                    grade_on(current="W-2", promotions=promotions, day=today), "W-2"
                )
                self.assertGreater(career.retire_on, career.w4)
                self.assertGreater(career.w3, today)
                self.assertEqual(career.retire_on.year - career.basd.year, 20)


if __name__ == "__main__":
    unittest.main()
