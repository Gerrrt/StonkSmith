"""Every LaunchAgent writes its log under ~/.stonksmith/logs, never /tmp.

The three shipped agents used to set StandardOutPath to /tmp/stonksmith-*.log.
Those logs carry account names and balances -- the runner echoes every step and
every broker prints what it valued -- and launchd creates the file with the
default umask, which on macOS leaves it world-readable, in a directory every
user on the machine shares. Any local account could read the portfolio.

It was invisible because it was documented as an accepted risk and worked
perfectly: the agents ran, the logs were where the docs said, and nothing about
a 0644 file in /tmp fails. ~/.stonksmith/logs is 0700, so a file there is
private whatever mode launchd gives it.

launchd expands neither ~ nor $HOME, so the plists carry a /PATH/TO/HOME
placeholder that the install command substitutes -- the same way /PATH/TO/
StonkSmith already works. A placeholder the install line forgets to replace is
a log launchd cannot open, so that half is pinned too.
"""

import plistlib
import unittest
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
SCRIPTS = REPO / "scripts"
AGENTS = ("nightly", "morning", "open")
LOG_DIR = "/PATH/TO/HOME/.stonksmith/logs/"


def _plist(name: str) -> dict[str, Any]:
    with (SCRIPTS / f"com.stonksmith.{name}.plist").open("rb") as f:
        return plistlib.load(f)


class TheLogsAreUnderTheOwnerOnlyDirectory(unittest.TestCase):
    def test_every_agent_is_checked(self) -> None:
        # Before the loops: a glob that stopped matching would leave them
        # asserting nothing.
        self.assertEqual(
            sorted(p.name for p in SCRIPTS.glob("com.stonksmith.*.plist")),
            sorted(f"com.stonksmith.{name}.plist" for name in AGENTS),
        )

    def test_stdout_and_stderr_are_in_the_logs_directory(self) -> None:
        for name in AGENTS:
            plist = _plist(name=name)

            for key in ("StandardOutPath", "StandardErrorPath"):
                with self.subTest(agent=name, key=key):
                    self.assertTrue(
                        plist[key].startswith(LOG_DIR),
                        f"{name} writes {key} to {plist[key]}, outside the 0700 "
                        "logs directory",
                    )

    def test_the_install_command_fills_in_home(self) -> None:
        # The placeholder is only safe if the documented install replaces it.
        for name in AGENTS:
            text = (SCRIPTS / f"com.stonksmith.{name}.plist").read_text()

            with self.subTest(agent=name):
                self.assertIn("s|/PATH/TO/HOME|$HOME|", text)
                # mkdir alone gives 0755 under the usual umask and changes
                # nothing on a directory that already exists, so another local
                # user could open the first log before StonkSmith's own setup
                # ever ran. The chmod is what makes the directory private.
                self.assertIn("chmod 700 ~/.stonksmith ~/.stonksmith/logs", text)


if __name__ == "__main__":
    unittest.main()
