# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""
Whether anything in the databases is worth interrupting somebody for.

The brief answers "what moved" when somebody opens it, and `stale` answers
"what stopped" with an exit status nobody reads unless it pages. Neither one
reaches a person who is not already looking. This does: it reads the same
databases, applies five rules, and posts one desktop notification when a rule
fires.

**Every rule reuses an answer that already exists rather than computing its
own.** The portfolio move is read off the Net Worth series through
``totals_by_date``, for the reason ``etc/brief.py`` opens with -- summing
per-broker snapshots by date reads a broker that did not run as a fall. Stale is
``stale_accounts``. Drift is ``allocation_breakdown`` against the configured
targets and band. A second implementation of any of those would be a second
place for them to disagree.

**An alert is posted once, then held.** An alarm that fires more often than it
has news is the one that gets muted, and `docs/scheduling.md` opens by naming a
muted alarm as the failure the whole schedule exists to prevent. So each alert
carries a key, the keys posted are recorded with the day they were posted, and
a key still true on a later run stays quiet until ``repeat_days`` have passed.
A key that stops firing is forgotten, so a condition that clears and returns is
news again.

**What a notification says is not what the log says.** A banner is shown on
the lock screen and kept in Notification Center, which is a display anybody at
the machine can read. So the notification line carries percentages, tickers and
class names by default, and the printed line -- which goes to an owner-only log
-- carries the dollar amounts and account names as well.
"""

import contextlib
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Generator, Iterable
from dataclasses import dataclass
from pathlib import Path

from stonksmith.etc.brief import allocation_breakdown, holding_key, totals_by_date
from stonksmith.etc.config import AlertSettings
from stonksmith.etc.permissions import restrict
from stonksmith.etc.portfolio import (
    OBSERVED,
    HoldingRow,
    NetWorthRow,
    Portfolio,
    stale_accounts,
    stale_cutoff,
    stale_reason,
)

#: What the notification is titled. Fixed, so a banner is recognisable at a
#: glance and so nothing read from a database ever reaches the title.
TITLE: str = "StonkSmith"

#: The longest notification body posted. macOS truncates a banner at around
#: this length anyway; cutting it here means the cut lands on a separator
#: rather than mid-word, and that the count of what was cut is what shows.
BODY_LIMIT: int = 220

#: The AppleScript that posts a notification. The text arrives as arguments
#: rather than spliced into the script, which is the whole security argument
#: for this constant: account names and tickers are text a broker supplied,
#: and a quote inside one would otherwise end the string literal and run
#: whatever followed it as AppleScript -- `do shell script` included.
#:
#: The title is item 1 and the body item 2, in that order on purpose: osascript
#: reads options with getopt until the first operand, so the first operand
#: must be one nothing outside this file can shape. A body that went first and
#: began "-e" was read as another script line. See post().
NOTIFY_SCRIPT: tuple[str, ...] = (
    "on run argv",
    "display notification (item 2 of argv) with title (item 1 of argv)",
    "end run",
)


@dataclass(frozen=True, slots=True)
class Alert:
    """One condition worth a person's attention."""

    #: Stable across runs for as long as the condition is the same condition.
    #: What the hold is keyed on, so it must not contain anything that changes
    #: nightly while the condition stands -- a day count, a percentage.
    key: str

    #: "move", "position", "stale", "units", "drift" or "unreadable".
    kind: str

    #: The full sentence, for the printed report and the log.
    detail: str

    #: The sentence a lock screen may show. No dollar figure, no account name,
    #: unless show_details asked for them.
    summary: str


def _signed(pct: float) -> str:
    """
    A percentage with the direction a reader looks for first.
    :param pct: A fraction, signed
    :return: e.g. "down 3.4%"
    :rtype: str
    """

    return f"{'up' if pct >= 0 else 'down'} {abs(pct) * 100:.1f}%"


def portfolio_move(
    series: Iterable[NetWorthRow], threshold: float, details: bool
) -> list[Alert]:
    """
    The portfolio total between its two latest dates, if it moved past the threshold.

    On the series axis, where every date sums the same set of accounts, so a
    night on which only one broker ran reports that broker's movement and not
    four brokers' silence. The sentence says how many accounts were actually
    read on the latest date, for the brief's reason: a carried value is not a
    measurement, and a move built mostly from carried values is smaller news
    than its percentage suggests.

    Keyed on the date, so each new reading is new news and the same reading is
    posted once however many times the check runs before the next scrape.
    :param series: The account series
    :param threshold: Percent; 0 turns the rule off
    :param details: Whether the summary may carry the dollar amount
    :return: Zero or one alert
    :rtype: list[Alert]
    """

    rows: list[NetWorthRow] = list(series)
    totals: dict[str, float] = totals_by_date(rows=rows)

    if threshold <= 0 or len(totals) < 2:
        return []

    before, latest = sorted(totals)[-2:]
    was: dict[tuple[str, str], float] = _marks(rows=rows, on=before)
    now: dict[tuple[str, str], float] = _marks(rows=rows, on=latest)
    # Summed over the accounts present on both dates and no others. The series
    # carries an account for thirty days and then drops it, and a new one joins
    # at its first reading -- so the two dates' full totals can cover different
    # accounts, and a broker going past its carry would read as the portfolio
    # losing that broker's whole value overnight.
    both: set[tuple[str, str]] = was.keys() & now.keys()
    prior: float = sum(was[key] for key in both)
    delta: float = sum(now[key] for key in both) - prior

    if not prior or abs(delta / prior) * 100 < threshold:
        return []

    pct: float = delta / abs(prior)
    on: list[NetWorthRow] = [row for row in rows if row.date == latest]
    read: int = sum(1 for row in on if row.basis == OBSERVED)
    amount: str = f"{'+' if delta >= 0 else '-'}${abs(delta):,.2f}"
    basis: str = f"{read} of {len(on)} accounts read on {latest}"
    left: int = len((was.keys() | now.keys()) - both)
    basis += f"; {left} not on both dates and left out" if left else ""

    return [
        Alert(
            key=f"move:portfolio:{latest}",
            kind="move",
            detail=f"Portfolio {_signed(pct)} ({amount}) since {before}; {basis}.",
            summary=(
                f"Portfolio {_signed(pct)}"
                + (f" ({amount})" if details else "")
                + f" since {before}"
            ),
        )
    ]


def _marks(rows: Iterable[NetWorthRow], on: str) -> dict[tuple[str, str], float]:
    """
    Every account's value on one date of the series, in dollars.
    :param rows: The account series
    :param on: The date
    :return: (broker, account_key) to value
    :rtype: dict[tuple[str, str], float]
    """

    return {
        (row.broker, row.account_key): row.value
        for row in rows
        if row.date == on and row.value is not None and row.currency == "USD"
    }


def _latest_two_prices(
    rows: Iterable[HoldingRow],
) -> dict[tuple[str, str, str], list[tuple[str, float, HoldingRow]]]:
    """
    Each position's two most recent priced readings, oldest first.

    One price per reading. Two rows of one fund in one snapshot are two lots of
    the same thing at the same price, so the first is as good as either.
    :param rows: Every position from every snapshot
    :return: Identity to at most two (scraped_at, price, row) readings
    :rtype: dict[tuple[str, str, str], list[tuple[str, float, HoldingRow]]]
    """

    readings: dict[tuple[str, str, str], dict[str, tuple[float, HoldingRow]]] = {}

    for row in rows:
        if not row.symbol or row.price is None or row.price <= 0 or not row.scraped_at:
            continue

        readings.setdefault(holding_key(row=row), {}).setdefault(
            row.scraped_at, (row.price, row)
        )

    return {
        key: [(when, *marks[when]) for when in sorted(marks)[-2:]]
        for key, marks in readings.items()
        if len(marks) >= 2
    }


def position_moves(
    history: Iterable[HoldingRow], threshold: float, details: bool
) -> list[Alert]:
    """
    Every position whose price moved past the threshold between its last two readings.

    Price rather than value. Value moves when units do, so a value rule would
    report every purchase as the fund jumping and every sale as it collapsing;
    the price is the part that is news.
    :param history: Every position from every snapshot
    :param threshold: Percent; 0 turns the rule off
    :param details: Whether the summary may name the account
    :return: One alert per position that moved, largest move first
    :rtype: list[Alert]
    """

    if threshold <= 0:
        return []

    found: list[tuple[float, Alert]] = []

    for key, pair in _latest_two_prices(rows=history).items():
        (_, was, _), (when, now, row) = pair
        pct: float = (now - was) / was

        if abs(pct) * 100 < threshold:
            continue

        where: str = f"{row.broker} / {row.account}"
        found.append(
            (
                abs(pct),
                Alert(
                    key=f"position:{key[0]}:{key[1]}:{key[2]}:{when}",
                    kind="position",
                    detail=(
                        f"{row.symbol} {_signed(pct)} in {where} "
                        f"(${was:,.2f} to ${now:,.2f})."
                    ),
                    summary=f"{row.symbol} {_signed(pct)}"
                    + (f" in {row.account}" if details else ""),
                ),
            )
        )

    return [alert for _, alert in sorted(found, key=lambda kv: kv[0], reverse=True)]


def stale(
    portfolio: Portfolio, today: dt.date, days: int, details: bool
) -> list[Alert]:
    """
    Every account with no fresh As Of, through the same rule `stale` applies.

    Keyed on the account and not on its age, so an account that goes on being
    stale is one condition rather than a new one every night it gets older.
    :param portfolio: What the workspace holds
    :param today: The day being reported on
    :param days: The window
    :param details: Whether the summary may name the account
    :return: One alert per stale account
    :rtype: list[Alert]
    """

    rows = stale_accounts(
        portfolio=portfolio, cutoff=stale_cutoff(today=today, days=days)
    )

    return [
        Alert(
            key=f"stale:{row.broker}:{row.account_key}",
            kind="stale",
            detail=(
                f"{row.broker} / {row.account} has not updated: "
                f"{stale_reason(as_of=row.as_of, today=today)}."
            ),
            summary=(
                f"{row.account} ({row.broker}) has not updated"
                if details
                else f"A {row.broker} account has not updated in {days}+ days"
            ),
        )
        for row in rows
    ]


#: Brokers whose unit count only a person can refresh, and the command that does.
#: Ally honours no restored session (docs/scheduling.md), so its scheduled run
#: reprices the units the last signed-in run read. That run's As Of is today's
#: price date, which is why `stale` never sees the count ageing and this rule
#: exists. Manual and TSP counts are typed into config and stay true until a
#: deposit, which those brokers accrue for themselves, so they are not here: an
#: account that is simply not funded would otherwise post forever.
SIGN_IN_COUNTED: dict[str, str] = {
    "ally": "uv run stonksmith ally -M ally --manual-login",
}


def _counted_on(stamp: str | None) -> dt.date | None:
    """
    The day a units_as_of stamp names, or None when it names none.

    Ally writes a timestamp ("2026-08-07 20:40:18"); the date is all that is
    compared, so the first ten characters are read and anything else is None
    rather than an exception -- one odd row must not cost the night's alerts.
    """

    if not stamp:
        return None

    try:
        return dt.date.fromisoformat(stamp.strip()[:10])

    except ValueError:
        return None


def unconfirmed_units(
    holdings: Iterable[HoldingRow], today: dt.date, days: int, details: bool
) -> list[Alert]:
    """
    Every sign-in-counted account whose units no sign-in has confirmed lately.

    Per account, on the newest count among its current holdings: a position
    bought at the last sign-in is as fresh as the account. An account with no
    stamp at all is left alone -- that is a database older than the column, and
    the first signed-in run fills it. Keyed on the account, like stale, so the
    hold sees the 31st day as the same condition as the 30th.
    :param holdings: What is held now
    :param today: The day being reported on
    :param days: How old a count may get; 0 disables the rule
    :param details: Whether the summary may name the account
    :return: One alert per account whose count is too old
    :rtype: list[Alert]
    """

    if days <= 0:
        return []

    newest: dict[tuple[str, str], tuple[dt.date, HoldingRow]] = {}

    for row in holdings:
        if row.broker not in SIGN_IN_COUNTED:
            continue

        counted: dt.date | None = _counted_on(row.units_as_of)

        if counted is None:
            continue

        key: tuple[str, str] = (row.broker, row.account_key)

        if key not in newest or counted > newest[key][0]:
            newest[key] = (counted, row)

    cutoff: dt.date = today - dt.timedelta(days=days)
    found: list[Alert] = []

    for (broker, account_key), (counted, row) in sorted(newest.items()):
        if counted >= cutoff:
            continue

        age: int = (today - counted).days
        found.append(
            Alert(
                key=f"units:{broker}:{account_key}",
                kind="units",
                detail=(
                    f"{broker} / {row.account} is valued on units last read "
                    f"{counted.isoformat()}, {age} days ago; a deposit since is "
                    f"missing. Sign in: {SIGN_IN_COUNTED[broker]}"
                ),
                summary=(
                    f"{row.account} ({broker}) needs a sign-in to recount units"
                    if details
                    else f"A {broker} account needs a sign-in; units {days}+ days old"
                ),
            )
        )

    return found


def drift(
    holdings: Iterable[HoldingRow],
    classes: dict[str, str],
    targets: dict[str, float],
    band: float,
) -> list[Alert]:
    """
    Every targeted asset class further than the band from its target.

    The brief's own breakdown, so the page and the notification cannot disagree
    about how far a class sits. Keyed on the class and the side it is on, so a
    class that stays overweight is one condition, and one that swings from over
    to under is a new one.

    Class names are the operator's own labels rather than anything a broker
    reported, so the summary carries them either way.
    :param holdings: The current positions
    :param classes: Symbol to asset class
    :param targets: Class to percentage
    :param band: Points either side of the target that go unremarked
    :return: One alert per class outside the band
    :rtype: list[Alert]
    """

    if not classes or not targets:
        return []

    alerts: list[Alert] = []

    for entry in allocation_breakdown(
        rows=holdings, classes=classes, baseline={}, targets=targets
    ):
        if entry.off is None or abs(entry.off) <= band:
            continue

        side: str = "over" if entry.off > 0 else "under"
        sentence: str = (
            f"{entry.label} {abs(entry.off):.1f} pts {side} target "
            f"({entry.share * 100:.1f}% held, {entry.target:g}% aimed)"
        )
        alerts.append(
            Alert(
                key=f"drift:{entry.label}:{side}",
                kind="drift",
                detail=f"{sentence}.",
                summary=sentence,
            )
        )

    return alerts


def unreadable(portfolio: Portfolio) -> list[Alert]:
    """
    Every database that would not open.

    An alert as well as a failure, because the failure only reaches whoever
    reads the exit status, and a total missing a broker's money is the one
    finding worse than any of the others here.
    :param portfolio: What the workspace holds
    :return: One alert per database that could not be read
    :rtype: list[Alert]
    """

    return [
        Alert(
            key=f"unreadable:{name}",
            kind="unreadable",
            detail=f"{name} could not be read ({reason}).",
            summary=f"{name} could not be read",
        )
        for name, reason in portfolio.unreadable
    ]


def evaluate(
    portfolio: Portfolio,
    settings: AlertSettings,
    today: dt.date,
    allocation: tuple[dict[str, str], dict[str, float], float] | None = None,
) -> list[Alert]:
    """
    Every alert the workspace raises today, most urgent kind first.
    :param portfolio: What the workspace holds, read with history
    :param settings: The [ALERTS] thresholds
    :param today: The day being reported on
    :param allocation: (asset classes, targets, drift band), or None to skip drift
    :return: The alerts, unheld
    :rtype: list[Alert]
    """

    details: bool = settings.show_details
    found: list[Alert] = unreadable(portfolio=portfolio)
    found += stale(
        portfolio=portfolio, today=today, days=settings.stale_days, details=details
    )
    found += unconfirmed_units(
        holdings=portfolio.holdings,
        today=today,
        days=settings.units_days,
        details=details,
    )
    found += portfolio_move(
        series=portfolio.net_worth, threshold=settings.portfolio_move, details=details
    )
    # Only what is held now. The history keeps every position ever held, and a
    # fund sold the day after it fell would otherwise raise that fall forever:
    # its last two readings never change again, so neither does its key, and
    # the hold would repost it every window.
    held: set[tuple[str, str, str]] = {
        holding_key(row=row) for row in portfolio.holdings
    }
    found += position_moves(
        history=(
            row for row in portfolio.holdings_history if holding_key(row=row) in held
        ),
        threshold=settings.position_move,
        details=details,
    )

    # Not over a partial portfolio. A broker that would not open takes its
    # holdings with it, and a balanced book missing its bond broker reads as
    # all stock -- two drift alerts that are artefacts of the missing data,
    # which the unreadable alert above already reports.
    if settings.drift and allocation is not None and not portfolio.unreadable:
        classes, targets, band = allocation
        found += drift(
            holdings=portfolio.holdings, classes=classes, targets=targets, band=band
        )

    return found


def _read_state(path: Path) -> dict[str, dict[str, str]]:
    """
    The whole state file: workspace to (alert key to ISO day posted).

    Anything unreadable reads as nothing posted. The cost of that is one repeat
    notification; the cost of the opposite -- a corrupt file that held every
    alert forever -- is silence, which is the cost this module exists to avoid.
    :param path: The state file
    :return: What every workspace has posted
    :rtype: dict[str, dict[str, str]]
    """

    try:
        loaded: object = json.loads(path.read_text(encoding="utf-8"))

    # RecursionError is json refusing nesting too deep for its stack; it is
    # not a ValueError, and this file is promised to read as nothing posted
    # whatever it holds.
    except OSError, ValueError, RecursionError:
        return {}

    if not isinstance(loaded, dict):
        return {}

    return {
        str(workspace): {str(k): v for k, v in keys.items() if isinstance(v, str)}
        for workspace, keys in loaded.items()
        if isinstance(keys, dict)
    }


def read_posted(path: Path, workspace: str) -> dict[str, str]:
    """
    What one workspace has posted, and on which day.

    Per workspace, because the portfolios are. A key such as
    ``move:portfolio:<date>`` names no workspace, so one shared table would let
    a move posted for one portfolio hold a different move in another.
    :param path: The state file
    :param workspace: The workspace being reported on
    :return: Alert key to the ISO day it was last posted
    :rtype: dict[str, str]
    """

    return _read_state(path=path).get(workspace, {})


def due(
    alerts: Iterable[Alert], posted: dict[str, str], today: dt.date, repeat_days: int
) -> list[Alert]:
    """
    The alerts that are news: never posted, or last posted long enough ago.
    :param alerts: Everything true today
    :param posted: Key to the day it was last posted
    :param today: The day being reported on
    :param repeat_days: How long a posted alert stays quiet
    :return: The alerts to post, in the order given
    :rtype: list[Alert]
    """

    fresh: list[Alert] = []

    for alert in alerts:
        when: str | None = posted.get(alert.key)

        try:
            last: dt.date | None = dt.date.fromisoformat(when) if when else None

        except ValueError:
            last = None

        if last is None or (today - last).days >= repeat_days:
            fresh.append(alert)

    return fresh


def remember(
    path: Path,
    workspace: str,
    alerts: Iterable[Alert],
    sent: Iterable[Alert],
    today: dt.date,
    complete: bool = True,
) -> None:
    """
    Record what was posted, and forget whatever is no longer true.

    Forgetting is half the rule. A key kept after its condition cleared would
    hold the condition's return for the rest of the window, and a return is
    exactly the news worth posting. Only this workspace's keys are rewritten;
    a quiet run in one portfolio must not clear what another is holding.

    The file is read again here rather than handed in, so the other
    workspaces' entries are whatever is on disk now.
    :param path: The state file
    :param workspace: The workspace being reported on
    :param alerts: Everything true today
    :param sent: The ones that actually reached a person today. A post that
        failed is not one of them, so it stays due and is tried again.
    :param today: The day being reported on
    :param complete: Whether every database was read. When one was not, an
        alert missing today may only be unevaluated rather than cleared, so
        nothing is forgotten: forgetting it would repost it inside the window
        the night the database opens again.
    """

    state: dict[str, dict[str, str]] = _read_state(path=path)
    posted: dict[str, str] = state.get(workspace, {})
    stamped: set[str] = {alert.key for alert in sent}
    kept: dict[str, str] = {} if complete else dict(posted)
    kept.update(
        {
            alert.key: today.isoformat() if alert.key in stamped else posted[alert.key]
            for alert in alerts
            if alert.key in stamped or alert.key in posted
        }
    )
    state[workspace] = kept

    # Written beside the file and renamed over it, so a reader never sees half
    # a file: a torn one reads as nothing posted, which reposts everything.
    # mkstemp creates it 0600, and keys name accounts, which is the reason the
    # databases are restricted too.
    handle, scratch = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")

    with os.fdopen(handle, "w", encoding="utf-8") as f:
        f.write(json.dumps(state, indent=2, sort_keys=True))

    Path(scratch).replace(path)
    restrict(path=path)


@contextlib.contextmanager
def locked(path: Path) -> Generator[None]:
    """
    Hold an exclusive lock for one read-post-record cycle.

    Two runs that overlap -- a kickstart while the nightly agent is still going
    -- would otherwise both find the same alert due and both post it, and the
    second save would overwrite the first. The lock is a separate file, owner
    only, so the state file itself can still be replaced atomically. Where
    there is no fcntl the cycle runs unlocked, on permissions.py's reasoning:
    hardening the common case must not fail the uncommon one.
    :param path: The state file the lock guards
    :return: A context for the cycle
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


def body(alerts: list[Alert]) -> str:
    """
    One notification body for any number of alerts.

    One banner rather than one per alert. Five banners stacked after a bad night
    is a screen to dismiss; one that says five things is a thing to read.
    :param alerts: The alerts being posted, at least one
    :return: The text, within BODY_LIMIT
    :rtype: str
    """

    text: str = ""

    for shown, alert in enumerate(alerts):
        more: str = f" (+{len(alerts) - shown} more)"
        joined: str = f"{text}; {alert.summary}" if text else alert.summary

        if len(joined) + len(more) > BODY_LIMIT and text:
            return text + more

        text = joined

    return text[:BODY_LIMIT]


def channel(asked: str) -> str | None:
    """
    The osascript binary to post through, or None to only print.
    :param asked: "auto", "macos" or "none"
    :return: An absolute path, or None
    :rtype: str | None
    """

    if asked == "none":
        return None

    if sys.platform != "darwin":
        return None

    return shutil.which("osascript")


def post(binary: str, text: str, title: str = TITLE) -> str | None:
    """
    Post one macOS notification.

    Argv only, no shell, and the text passed as an argument to the script rather
    than spliced into it -- see NOTIFY_SCRIPT for why that is the line between a
    notification and a code path a broker's account name can reach.
    :param binary: The osascript path ``channel`` found
    :param text: The body
    :param title: The title
    :return: None when it posted, otherwise why not
    :rtype: str | None
    """

    argv: list[str] = [binary]

    for line in NOTIFY_SCRIPT:
        argv += ["-e", line]

    try:
        # Title before text. getopt stops at the first operand, so the fixed
        # title ends option parsing and the body -- which can open with a
        # broker's ticker or account name -- is an operand whatever it starts
        # with. The other way round, a body beginning "-e" was one more line of
        # script. Not "--": that relies on osascript honouring it, and this
        # relies only on the operand being first.
        done = subprocess.run(  # noqa: S603 -- fixed binary and script, argv only
            [*argv, title, text],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )

    except (OSError, subprocess.SubprocessError) as e:
        return str(e)

    if done.returncode:
        return (done.stderr or "").strip() or f"osascript exited {done.returncode}"

    return None
