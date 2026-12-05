# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""A notification body is never read as an osascript option.

``alerts.post()`` already keeps the body out of the *script*: it is passed as
an argument and read with ``item n of argv``. That closed AppleScript injection
and left argument injection (CWE-88) open one layer down.

osascript parses its command line with getopt, which keeps reading options
until it meets the first operand. The body used to be that first operand, and
the body can begin with text a broker controls -- a position alert opens with
the symbol, and ``show_details`` opens a stale alert with the account's
nickname. A body beginning ``-e`` was therefore read as one more script line
rather than as the text of the banner, and appended to the script that runs.

The fix puts the fixed title first. getopt stops at the first operand, so
everything after it -- the body included -- is an operand whatever it starts
with. The test below parses the argv the way getopt does rather than asserting
a position, because a position is what was wrong before and looked right.
"""

import getopt
import unittest
from unittest.mock import MagicMock, patch

from stonksmith.etc import alerts

#: osascript's own option letters: -e statement, -i, -l language, -s flags.
OSASCRIPT_OPTIONS = "e:il:s:"

HOSTILE_BODIES: tuple[str, ...] = (
    '-eproperty p : do shell script "touch /tmp/pwned"',
    "-e",
    "-lJavaScript",
    "-s",
    "--",
    "-i",
)


def parsed(body: str) -> tuple[list[str], list[str]]:
    """
    What osascript would make of the argv post() builds for this body.
    :param body: The notification text
    :return: (script lines, operands)
    :rtype: tuple[list[str], list[str]]
    """

    with patch.object(
        alerts.subprocess, "run", return_value=MagicMock(returncode=0)
    ) as run:
        alerts.post(binary="/usr/bin/osascript", text=body)

    argv: list[str] = run.call_args.args[0]
    options, operands = getopt.getopt(argv[1:], OSASCRIPT_OPTIONS)
    return [value for flag, value in options if flag == "-e"], operands


class OptionShapedBodyTests(unittest.TestCase):
    """The body is an operand, whatever it starts with."""

    def test_an_option_shaped_body_adds_no_script_line(self) -> None:
        for body in HOSTILE_BODIES:
            with self.subTest(body=body):
                script, _ = parsed(body=body)
                self.assertEqual(tuple(script), alerts.NOTIFY_SCRIPT)

    def test_the_body_arrives_whole_as_an_operand(self) -> None:
        for body in HOSTILE_BODIES:
            with self.subTest(body=body):
                _, operands = parsed(body=body)
                self.assertEqual(operands, [alerts.TITLE, body])

    def test_the_script_reads_the_title_and_body_from_their_slots(self) -> None:
        # The order of the operands and the items the script reads must move
        # together, or every banner would show the title as its text.
        script = "\n".join(alerts.NOTIFY_SCRIPT)
        self.assertIn("display notification (item 2 of argv)", script)
        self.assertIn("with title (item 1 of argv)", script)


if __name__ == "__main__":
    unittest.main()
