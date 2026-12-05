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
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from config_isolation import UserConfigMixin
from stonksmith.etc.demo import ACCOUNTS, HISTORY_DAYS, main, seed_home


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


if __name__ == "__main__":
    unittest.main()
