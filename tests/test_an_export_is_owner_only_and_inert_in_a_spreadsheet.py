# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""``export`` writes an owner-only file whose cells no spreadsheet will run.

Two findings from docs/pentest-report.md (SS-02 and SS-03), both on
``write_csv()``, which is what ``export`` in ``stonksmithdb`` calls with the
whole history.

**The file took the umask.** SECURITY.md says everything StonkSmith writes is
owner-only, and that was true of everything under ``~/.stonksmith`` -- because
the *directory* is 0700, not because each file is. An export goes wherever the
operator points it, which is usually the working directory or ``/tmp``, so it
landed 0644: every balance and transaction this tool has recorded, readable by
every account on the machine. Nothing printed, and nothing tested the mode.

**A cell could be a formula.** Account nicknames and transaction descriptions
are text a broker, or someone who can send money to the account, controls. A
description of ``=HYPERLINK("https://…",…)`` exported verbatim is a live
formula the moment the CSV opens in Excel or Numbers (CWE-1236). The sheet sync
already writes RAW for this reason; the CSV path had no equivalent.

A text cell that opens with ``=``, ``+``, ``-``, ``@``, a tab or a carriage
return now gets a leading apostrophe, which spreadsheets read as "this is
text". A cell that is a number -- including a negative one written as text --
is left alone, so the export still sums.
"""

import csv
import os
import stat
import tempfile
import unittest
from pathlib import Path

from stonksmith.helpers.db import write_csv


def mode(path: Path) -> int:
    """
    :param path: A file
    :return: Its permission bits
    :rtype: int
    """

    return stat.S_IMODE(path.stat().st_mode)


def cells(path: Path) -> list[list[str]]:
    """
    :param path: A CSV write_csv wrote
    :return: Its rows, header included
    :rtype: list[list[str]]
    """

    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.reader(f, delimiter=";", escapechar="\\"))


class OwnerOnlyTests(unittest.TestCase):
    """The export is 0600 wherever it goes."""

    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.dir = Path(scratch.name)
        self.umask = os.umask(0o022)
        self.addCleanup(os.umask, self.umask)

    def test_a_new_file_is_owner_only(self) -> None:
        target = self.dir / "transactions.csv"
        write_csv(filename=target, headers=("A",), entries=[("1",)])
        self.assertEqual(mode(target), 0o600)

    def test_an_existing_readable_file_is_narrowed(self) -> None:
        target = self.dir / "transactions.csv"
        target.write_text("old\n")
        target.chmod(0o644)
        write_csv(filename=target, headers=("A",), entries=[("1",)])
        self.assertEqual(mode(target), 0o600)
        self.assertEqual(cells(target), [["A"], ["1"]])

    def test_a_reader_of_the_old_file_never_sees_the_new_one(self) -> None:
        # fchmod does not revoke a descriptor someone opened while the file
        # was 0644, and O_TRUNC writes the new history into that same inode.
        # A new file renamed over the old one leaves that reader where it was.
        target = self.dir / "transactions.csv"
        target.write_text("old\n")
        target.chmod(0o644)

        with target.open(encoding="utf-8") as earlier:
            write_csv(filename=target, headers=("A",), entries=[("secret",)])
            self.assertEqual(earlier.read(), "old\n")

        self.assertEqual(cells(target), [["A"], ["secret"]])

    def test_no_scratch_file_is_left_beside_it(self) -> None:
        target = self.dir / "transactions.csv"
        write_csv(filename=target, headers=("A",), entries=[("1",)])
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), [target.name])

    def test_a_failed_write_leaves_neither_file_nor_scratch(self) -> None:
        target = self.dir / "missing" / "transactions.csv"
        write_csv(filename=target, headers=("A",), entries=[("1",)])
        self.assertEqual(list(self.dir.iterdir()), [])


class InertCellTests(unittest.TestCase):
    """No text cell opens as a formula."""

    def setUp(self) -> None:
        handle, name = tempfile.mkstemp(suffix=".csv")
        os.close(handle)
        self.target = Path(name)
        self.addCleanup(self.target.unlink)

    def written(self, *row: object) -> list[str]:
        write_csv(filename=self.target, headers=("H",) * len(row), entries=[row])
        return cells(self.target)[1]

    def test_formula_triggers_are_neutralised(self) -> None:
        for text in (
            '=HYPERLINK("http://x","y")',
            "+1+1",
            "-2+3",
            "@SUM(A1)",
            "\t=1",
            "\r=1",
        ):
            with self.subTest(text=text):
                self.assertEqual(self.written(text), ["'" + text])

    def test_numbers_are_left_to_sum(self) -> None:
        self.assertEqual(
            self.written(-12.5, "-12.50", 3, "1,234.56"),
            ["-12.5", "-12.50", "3", "1,234.56"],
        )

    def test_ordinary_text_is_unchanged(self) -> None:
        self.assertEqual(
            self.written("Schwab / Example 529", "VTI"), ["Schwab / Example 529", "VTI"]
        )

    def test_the_header_is_neutralised_too(self) -> None:
        write_csv(filename=self.target, headers=("=1",), entries=[])
        self.assertEqual(cells(self.target)[0], ["'=1"])


if __name__ == "__main__":
    unittest.main()
