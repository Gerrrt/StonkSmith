"""Print every package uv.lock pins, as name==version, for pip-audit to check.

Not `uv export`. The export is right for installing and wrong for auditing: it
carries each package's environment marker, and pip-audit skips any requirement
whose marker does not match the machine it runs on. CI runs on Ubuntu, so a
Windows-only package such as pywin32-ctypes was in the lock, in the export, and
never audited -- an advisory against it would not have failed the gate.

Reading the lock directly drops the markers on purpose: every pinned version
is checked, whichever platform it installs on. The editable project itself is
left out, since it is this repository and not on PyPI.

    uv run python scripts/locked_requirements.py > "$dir/requirements.txt"
    uv run pip-audit -r "$dir/requirements.txt" --no-deps --disable-pip
"""

import sys
import tomllib
from pathlib import Path

LOCK = Path(__file__).resolve().parent.parent / "uv.lock"


def locked(lock: Path = LOCK) -> list[str]:
    """
    Every registry package in the lock, pinned.
    :param lock: Path to uv.lock
    :return: One "name==version" per package, sorted
    :rtype: list[str]
    """

    with lock.open("rb") as f:
        packages = tomllib.load(f)["package"]

    return sorted(
        f"{package['name']}=={package['version']}"
        for package in packages
        if "registry" in package.get("source", {})
    )


if __name__ == "__main__":
    sys.stdout.write("".join(f"{line}\n" for line in locked()))
