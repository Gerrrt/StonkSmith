# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""
How each scheduled step went the last time it ran, so `alerts` can say so.

`alerts` reads the databases, and the databases only show what a step wrote.
They cannot show a step that failed, and they show a sign-in that lapsed only
days later, when an account goes stale. Three things fall in that gap: a
Wealthfolio push that failed (the dashboard stops moving and no database
notices), a Monarch or Wealthfolio token that was refused, and a connection the
aggregator disabled while the other accounts on the run still synced. The run
log has all three, and on a laptop the run log is read by nobody.

So each step writes one line here when it finishes: whether it worked, and what
a person has to do, if anything. `alerts` turns a failed step into an alert and
a step that needs a person into a sign-in alert, held and forgotten like every
other alert.

**A person is needed, not just a retry.** A broker or the push calls
``need_person`` at the point it knows that no later run can succeed until
somebody signs in or reconnects. That is narrower than failing: a site that was
down tonight fails tonight and works tomorrow, and does not belong in the same
banner as a token that will be refused every night until it is replaced.

**Per workspace, owner-only, written by rename.** The reasons can name accounts,
like the alert state beside it, and two workspaces' steps are different steps.
"""

import contextlib
import datetime as dt
import json
import os
import tempfile
from collections.abc import Generator
from dataclasses import dataclass, field
from pathlib import Path

from stonksmith.etc.permissions import restrict

#: The step name the Wealthfolio push records under. Brokers record under
#: ``broker:<name>``.
PUSH_STEP: str = "wealthfolio"

#: How many reasons one step keeps. A run that skipped thirty accounts for the
#: same reason is one finding, and the file should not grow with the portfolio.
MAX_REASONS: int = 5

#: What a broker or the push has said needs a person, in this process. A module
#: global rather than a return value because the place that knows (a broker's
#: sign-in, a module's connection check, the push's token) is several calls
#: below the place that records (main() or the shell), and threading a list
#: through every broker interface for one flag would touch every broker.
#: One process runs one broker or one command, so nothing else shares it.
_needed: list[str] = []


def need_person(reason: str) -> None:
    """
    Note that no later run can succeed until somebody signs in or reconnects.
    :param reason: What to do, in a sentence. Kept for the log, not the banner
    """

    if reason not in _needed:
        _needed.append(reason)


def taken() -> list[str]:
    """
    Everything noted by ``need_person`` so far, and forget it.
    :return: The reasons, in the order they were noted
    :rtype: list[str]
    """

    found: list[str] = list(_needed)
    _needed.clear()

    return found


@dataclass(frozen=True, slots=True)
class StepHealth:
    """How one step went, the last time it ran."""

    #: When it finished, UTC.
    at: dt.datetime
    #: Whether it exited 0.
    ok: bool
    #: What somebody has to do before it can work again. Empty when nothing.
    needs: tuple[str, ...] = field(default_factory=tuple)


def _read_state(path: Path) -> dict[str, dict[str, object]]:
    """
    The whole file: workspace to (step to its last outcome, as stored).

    Anything unreadable reads as nothing recorded, on alerts.py's reasoning:
    the cost is one missed health alert, the cost of refusing to run is every
    alert, including the ones about the databases.
    :param path: The health file
    :return: What every workspace has recorded
    :rtype: dict[str, dict[str, object]]
    """

    try:
        loaded: object = json.loads(path.read_text(encoding="utf-8"))

    except OSError, ValueError, RecursionError:
        return {}

    if not isinstance(loaded, dict):
        return {}

    return {
        str(workspace): {str(step): entry for step, entry in steps.items()}
        for workspace, steps in loaded.items()
        if isinstance(steps, dict)
    }


def _parse(entry: object) -> StepHealth | None:
    """
    One stored outcome, or None when it is not one.
    :param entry: What the file held for a step
    :return: The outcome
    :rtype: StepHealth | None
    """

    if not isinstance(entry, dict):
        return None

    ok: object = entry.get("ok")
    at: object = entry.get("at")
    needs: object = entry.get("needs", [])

    if not isinstance(ok, bool) or not isinstance(at, str):
        return None

    try:
        when: dt.datetime = dt.datetime.fromisoformat(at)

    except ValueError:
        return None

    if when.tzinfo is None:
        when = when.replace(tzinfo=dt.UTC)

    listed: tuple[str, ...] = (
        tuple(str(item) for item in needs if isinstance(item, str))
        if isinstance(needs, list)
        else ()
    )

    return StepHealth(at=when, ok=ok, needs=listed[:MAX_REASONS])


def read(path: Path, workspace: str) -> dict[str, StepHealth]:
    """
    Every step one workspace has recorded, with its last outcome.
    :param path: The health file
    :param workspace: The workspace being reported on
    :return: Step name to its last outcome; malformed entries left out
    :rtype: dict[str, StepHealth]
    """

    steps: dict[str, object] = _read_state(path=path).get(workspace, {})
    parsed: dict[str, StepHealth] = {}

    for step, entry in steps.items():
        outcome: StepHealth | None = _parse(entry=entry)

        if outcome is not None:
            parsed[step] = outcome

    return parsed


@contextlib.contextmanager
def _locked(path: Path) -> Generator[None]:
    """
    Hold an exclusive lock for one read-modify-write of the file.

    The nightly agent runs steps in sequence, but a kickstart or a hand run can
    overlap it, and two writers that each read the file before either renamed
    would lose one step's line.
    :param path: The health file
    :return: A context for the update
    :rtype: Generator[None]
    """

    try:
        import fcntl

    except ImportError:  # pragma: no cover -- POSIX everywhere this runs
        yield
        return

    fd: int = os.open(path.with_suffix(".lock"), os.O_RDWR | os.O_CREAT, 0o600)

    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield

    finally:
        os.close(fd)


def record(
    path: Path,
    workspace: str,
    step: str,
    ok: bool,
    needs: list[str] | None = None,
    now: dt.datetime | None = None,
) -> None:
    """
    Write how one step went, replacing what it last recorded.

    Best-effort. A step that worked must not be turned into a failed run by a
    health file it could not write, so an OSError here is swallowed; the cost
    is one night with no health alert for that step, which `stale` still backs.
    :param path: The health file
    :param workspace: The workspace the step ran in
    :param step: The step name, ``broker:<name>`` or PUSH_STEP
    :param ok: Whether it exited 0
    :param needs: What somebody has to do before it can work again
    :param now: When it finished; the current time when None
    """

    when: dt.datetime = now or dt.datetime.now(tz=dt.UTC)
    entry: dict[str, object] = {
        "at": when.isoformat(timespec="seconds"),
        "ok": ok,
        "needs": list(needs or [])[:MAX_REASONS],
    }

    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)

        with _locked(path=path):
            state: dict[str, dict[str, object]] = _read_state(path=path)
            state.setdefault(workspace, {})[step] = entry
            handle, scratch = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")

            with os.fdopen(handle, "w", encoding="utf-8") as f:
                f.write(json.dumps(state, indent=2, sort_keys=True))

            Path(scratch).replace(path)
            restrict(path=path)
