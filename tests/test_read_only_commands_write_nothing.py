# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""`stonksmithdb stale` and `stonksmithdb retirement` leave a current home as found.

Both are documented as reads, and both used to write. Starting the shell ran
setup, wrote the workspace it had just read back to the config file, and let
the config loader write any option missing from the shipped defaults back too
-- through configparser, which drops every comment the operator wrote. None of
it showed: the values that came back were the values that went in, so only the
file's timestamp and its lost comments said anything had happened.

This runs both commands in a subprocess against an invented home with one
backfillable option removed, and compares every file's bytes and modification
time before and after. The databases are current and 0600, as the demo writes
them: a pending migration or a loose file mode is still fixed on open, by
design -- see READ_ONLY_COMMANDS.
"""

import datetime as dt
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import stonksmith.etc.config as etc_config
from config_isolation import UserConfigMixin
from home_isolation import isolated_home_env
from stonksmith.etc.demo import seed_home, write_history
from stonksmith.etc.stonksmithdb import READ_ONLY_COMMANDS


def survey(home: Path) -> dict[str, tuple[int, bytes]]:
    """Every file under the home, with its modification time and contents."""

    return {
        str(path.relative_to(home)): (path.stat().st_mtime_ns, path.read_bytes())
        for path in sorted(home.rglob("*"))
        if path.is_file()
    }


class Seeded(unittest.TestCase):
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

        # An option the shipped defaults carry and this file now does not, so
        # loading the config has something to backfill. A comment, so a
        # rewrite through configparser would show even if the bytes otherwise
        # matched.
        conf = self.home / ".stonksmith" / "stonksmith.conf"
        lines = [
            line
            for line in conf.read_text().splitlines()
            if not line.startswith("open_browser")
        ]
        conf.write_text("# the operator's own note\n" + "\n".join(lines) + "\n")


class ReadOnlyCommands(Seeded):
    def test_each_read_only_command_writes_nothing(self) -> None:
        self.assertEqual(
            READ_ONLY_COMMANDS,
            {"stale", "retirement", "audit", "harvest", "cashflow", "review"},
        )

        for command in sorted(READ_ONLY_COMMANDS):
            with self.subTest(command=command):
                before = survey(self.home)
                done = subprocess.run(
                    [sys.executable, "-m", "stonksmith.etc.stonksmithdb", command],
                    env=isolated_home_env(str(self.home)),
                    capture_output=True,
                    text=True,
                    check=False,
                )

                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                after = survey(self.home)
                changed = sorted(
                    name
                    for name in before.keys() | after.keys()
                    if before.get(name) != after.get(name)
                )
                self.assertEqual(changed, [])


class TheHold(UserConfigMixin, unittest.TestCase):
    """The hold is for the read-only commands alone: released, the backfill
    still writes, which is how a new option reaches an old file."""

    config_body = "[BRIEF]\nmovers = 5\n"

    def setUp(self) -> None:
        super().setUp()
        self.addCleanup(etc_config.hold_config_writes, False)
        self.path = Path(etc_config.user_cfg_path)

    def test_held_writes_nothing_but_still_answers_with_defaults(self) -> None:
        etc_config.hold_config_writes()

        config = etc_config.get_config()

        self.assertTrue(config.has_option("BRIEF", "open_browser"))
        self.assertEqual(self.path.read_text(), self.config_body)

    def test_released_backfills_as_before(self) -> None:
        etc_config.hold_config_writes(False)

        etc_config.get_config()

        self.assertIn("open_browser", self.path.read_text())


class TheReview(Seeded):
    def test_a_corrupt_cash_flow_costs_the_saving_line_and_not_the_year(self) -> None:
        workspace = self.home / ".stonksmith" / "workspaces" / "default"
        (workspace / "monarch.db").write_bytes(b"not a database" * 100)

        done = subprocess.run(
            [sys.executable, "-m", "stonksmith.etc.stonksmithdb", "review"],
            env=isolated_home_env(str(self.home)),
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertIn("Could not read the cash flow", done.stdout)
        self.assertIn("Investment growth", done.stdout)
        self.assertNotIn("Traceback", done.stderr)


if __name__ == "__main__":
    unittest.main()
