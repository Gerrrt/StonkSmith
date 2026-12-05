"""
db.py: Helpers for local database
"""

import contextlib
import csv
import os
import re
import tempfile
from collections.abc import Sequence
from pathlib import Path

import tabulate

#: What a spreadsheet reads as the start of a formula when it opens a CSV.
#: OWASP's list: the four operators, plus tab and carriage return, which some
#: importers strip before looking.
_FORMULA_TRIGGERS: tuple[str, ...] = ("=", "+", "-", "@", "\t", "\r")

#: A text cell that is a plain number, which is left alone so the export sums.
_PLAIN_NUMBER = re.compile(pattern=r"[+-]?[\d,]*\.?\d+")


def inert(cell: object) -> object:
    """
    A cell no spreadsheet will run as a formula.

    Account nicknames and transaction descriptions are text a broker -- or
    anyone who can send money to the account -- controls. Exported verbatim, a
    description of ``=HYPERLINK(...)`` is a live formula when the CSV is opened
    (CWE-1236). A leading apostrophe is how a spreadsheet is told "this is
    text"; a plain number, negative or not, keeps its value so a column still
    sums.
    :param cell: One value from a row
    :return: The value, with an apostrophe in front if it would be a formula
    :rtype: object
    """

    if (
        isinstance(cell, str)
        and cell.startswith(_FORMULA_TRIGGERS)
        and not _PLAIN_NUMBER.fullmatch(cell)
    ):
        return "'" + cell

    return cell


def print_table(data: list[list[str]], title: str) -> None:
    """
    Prints data in a table
    :param data: List of lists containing the table data
    :param title: Title of the table
    :return: None
    """

    print(title)
    print(tabulate.tabulate(tabular_data=data, headers="", tablefmt="grid"))
    print()


def write_csv(
    filename: str | Path,
    headers: Sequence[object],
    entries: Sequence[Sequence[object]],
) -> None:
    """
    Writes entries to a csv file
    :param filename:
    :param headers:
    :param entries:
    :return:
    """

    path: Path = Path(filename).expanduser()
    scratch: Path | None = None

    try:
        # A fresh 0600 file beside the target, renamed over it once written.
        #
        # Not chmodded after: an export goes wherever the operator points it --
        # usually the working directory or /tmp, outside the 0700 directory
        # that covers everything else -- and at the umask it was every
        # recorded balance, readable by every account on the machine.
        #
        # Not opened in place either, even with fchmod first. A file that was
        # 0644 may already be open in someone else's process, and narrowing the
        # mode revokes no descriptor; truncating writes the new history into
        # that same inode for them to read. Renaming a new inode over it leaves
        # that reader holding the old one. It also refuses, rather than writes
        # into, a file another user owns in a sticky directory such as /tmp:
        # the rename fails, which is reported below.
        handle, name = tempfile.mkstemp(
            dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
        )
        scratch = Path(name)

        with os.fdopen(handle, mode="w", newline="", encoding="utf-8") as f:
            write = csv.writer(
                f,
                delimiter=";",
                lineterminator="\n",
                escapechar="\\",
            )
            write.writerow([inert(cell=cell) for cell in headers])
            write.writerows([inert(cell=cell) for cell in row] for row in entries)

        scratch.replace(path)
        scratch = None

    except OSError as e:
        print(f"[-] Error writing CSV to {filename}: {e}")

    finally:
        if scratch is not None:
            with contextlib.suppress(OSError):
                scratch.unlink()


def write_list(filename: str | Path, entries: Sequence[object]) -> None:
    """
    Writes a list of strings to a text file.
    :param filename:
    :param entries:
    :return:
    """

    path: Path = Path(filename).expanduser()
    try:
        with path.open(mode="w", encoding="utf-8") as f:
            for line in entries:
                f.write(f"{line}\n")

    except OSError as e:
        print(f"[-] Error writing list to {filename}: {e}")
