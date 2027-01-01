# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""
demo.py: The whole tool, run against a household that does not exist.

``uv run stonksmith-demo`` builds a throwaway home directory, fills a workspace
with ninety days of invented accounts, and runs the read-only commands against
it -- the morning brief, the freshness check, the allocation and fee audit,
the tax-loss harvest finder, the cash flow, the year in review and the
retirement projection -- so anyone can see what StonkSmith produces without a
brokerage login, a Google account or a single real figure.

**Isolation is by HOME, not by flags.** Every path StonkSmith uses is named
relative to the home directory at import time (etc.paths), so the demo sets
HOME to its own directory and runs each step as a child process. Nothing reads
or writes the operator's ~/.stonksmith, and nothing needs a code path that
exists only for the demo: the commands it runs are the ones a real install
runs, against data shaped the way the real brokers write it.

Every number is generated from a fixed seed, so two runs on the same day print
the same thing. None of them is anybody's.
"""

import argparse
import datetime as dt
import os
import random
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

#: Days of history the workspace starts with.
HISTORY_DAYS = 90

#: How far before today the first brief is taken, so the second one has a
#: week of movement to report.
BASELINE_DAYS_AGO = 7

#: The fund the invented TSP account holds.
TSP_FUND = "L 2050"

#: Where a clone keeps a real published warrant officer pay page, and the
#: name the TSP broker would have cached it under.
FIXTURE_PAGE: Path = (
    Path(__file__).resolve().parents[3] / "tests" / "dfas_basic_pay_wo.html"
)
PAY_PAGE = "dfas-basic-pay-WO-2026.html"

#: Dropped in a home the demo built, so --out can reuse its own directory
#: while refusing anyone else's.
MARKER = ".stonksmith-demo"

#: Set in the child processes, so a nested call cannot re-home again.
DEMO_ENV = "STONKSMITH_DEMO_HOME"

CONFIG = """\
[STONKSMITH]
workspace = default

[TSP]
fund = {fund}
rank = W2
basd = {basd}
member_contribution = 5
agency_contribution = 5

[MANUAL]
accounts =
contributions =

[ACCOUNTS]
aliases =
    demo-brokerage / Individual = Joint Brokerage
    tsp / TSP {fund} = Thrift Savings Plan

[ALLOCATION]
asset_classes =
    VTI = US Stock
    VXUS = International Stock
    BND = Bond
    SPYM = US Stock
    {fund} = US Stock
targets =
    US Stock = 60
    International Stock = 20
    Bond = 20
tracks =
    VTI = US Stock Market
    SPYM = US Stock Market

[BRIEF]
open_browser = False

[FEES]
expense_ratios =
    VTI = 0.03
    VXUS = 0.05
    BND = 0.03
    SPYM = 0.02

[REVIEW]
benchmark =

[TAX]
taxable_accounts =
    demo-brokerage / Individual

[RETIREMENT]
retire_on = {retire_on}
plan = brs
promotions =
    W3 | {w3}
    W4 | {w4}
return_percent = 6
exclude_accounts =
    manual / Kid Trump Account
disability_percent = 40
medical_retire_on = {medical_on}
target_income = 55000
"""


@dataclass(frozen=True)
class Career:
    """The invented member's dates, placed around the day the demo runs."""

    basd: dt.date
    retire_on: dt.date
    w3: dt.date
    w4: dt.date
    #: A medical retirement a year short of twenty, to set beside the
    #: regular one.
    medical_on: dt.date

    @classmethod
    def around(cls, today: dt.date) -> Career:
        """
        A career sixteen years in on the day the demo runs.

        Relative rather than fixed: the retirement command checks the stated
        grade history against today's rank and refuses a date already past,
        so fixed dates would make the demo fail the day the first promotion
        came due -- on exactly the first look it exists for.
        :param today: The run date
        :return: Dates that are coherent with it
        :rtype: Career
        """

        first: dt.date = today.replace(day=1)

        def years_on(years: int, months: int = 0) -> dt.date:
            index: int = first.year * 12 + first.month - 1 + years * 12 + months
            return dt.date(index // 12, index % 12 + 1, 1)

        basd: dt.date = years_on(-16)
        return cls(
            basd=basd,
            retire_on=years_on(4),
            w3=years_on(0, 6),
            w4=years_on(3),
            medical_on=years_on(3),
        )


@dataclass(frozen=True)
class Position:
    """One invented holding: a symbol, a unit count and where its price starts."""

    symbol: str
    units: float
    start_price: float
    drift: float

    #: What was paid, as a multiple of the starting price. Below one is a
    #: gain; above it a loss, which is what gives `harvest` something to find.
    paid: float = 0.9


@dataclass(frozen=True)
class Account:
    """One invented account and what it holds."""

    broker: str
    key: str
    name: str
    positions: tuple[Position, ...]
    kind: str = "INVESTMENT"
    beneficiary: str | None = None


ACCOUNTS: tuple[Account, ...] = (
    Account(
        broker="demo-brokerage",
        key="demo-ind-0001",
        name="Individual",
        positions=(
            Position("VTI", 210.0, 285.0, 0.0004),
            Position("VXUS", 340.0, 64.0, 0.0002),
            Position("BND", 260.0, 72.0, 0.00005, paid=1.06),
        ),
    ),
    Account(
        broker="tsp",
        key="tsp-0001",
        name=f"TSP {TSP_FUND}",
        positions=(Position(TSP_FUND, 2600.0, 17.5, 0.0003),),
    ),
    Account(
        broker="manual",
        key="manual-trump",
        name="Kid Trump Account",
        positions=(Position("SPYM", 22.0, 74.0, 0.0004),),
    ),
    Account(
        broker="schwab529plan",
        key="529-0001",
        name="529 Plan",
        beneficiary="Kid",
        positions=(Position("VTI", 48.0, 285.0, 0.0004),),
    ),
)


def prices(account: Account, days: list[dt.date], seed: int) -> list[list[float]]:
    """
    A seeded random walk per position, one close per day.
    :param account: The account whose positions to price
    :param days: The dates, oldest first
    :param seed: The random seed
    :return: One list of closes per position, aligned with days
    :rtype: list[list[float]]
    """

    walk = random.Random(f"{seed}-{account.key}")  # noqa: S311 -- not crypto
    series: list[list[float]] = []

    for position in account.positions:
        price: float = position.start_price
        closes: list[float] = []

        for _ in days:
            price *= 1 + position.drift + walk.gauss(0, 0.009)
            closes.append(round(price, 2))

        series.append(closes)

    return series


def write_history(workspace: Path, through: dt.date, seed: int = 1776) -> None:
    """
    Write a snapshot per account per day, up to and including one date.

    Snapshots are keyed on (account, scraped_at), so writing the same day again
    replaces it rather than duplicating it -- which is what lets the demo write
    the first stretch, take a brief, then write the rest.
    :param workspace: The workspace directory
    :param through: The last date to write
    :param seed: The random seed
    """

    from stonksmith.etc.broker_db import BrokerDatabase
    from stonksmith.etc.infrastructure import create_db_engine
    from stonksmith.etc.records import AccountIdentity, Holding

    end: dt.date = dt.datetime.now(tz=dt.UTC).date()
    days: list[dt.date] = [
        end - dt.timedelta(days=back) for back in range(HISTORY_DAYS, -1, -1)
    ]

    for account in ACCOUNTS:
        db = BrokerDatabase(
            db_engine=create_db_engine(db_path=workspace / f"{account.broker}.db"),
            broker=account.broker,
        )
        identity = AccountIdentity(
            account_key=account.key,
            display_name=account.name,
            source=account.broker,
            kind=account.kind,
            beneficiary=account.beneficiary,
        )
        closes: list[list[float]] = prices(account=account, days=days, seed=seed)

        for index, day in enumerate(days):
            if day > through:
                break

            holdings: list[Holding] = [
                Holding(
                    symbol=position.symbol,
                    name=position.symbol,
                    units=position.units,
                    price=closes[slot][index],
                    value=round(position.units * closes[slot][index], 2),
                    # Bought below where the walk starts, so the gain columns
                    # have something to say -- except the bond fund, bought
                    # above it, so the harvest report does too.
                    cost_basis=round(
                        position.units * position.start_price * position.paid, 2
                    ),
                    units_as_of=day.isoformat() if account.broker == "tsp" else None,
                )
                for slot, position in enumerate(account.positions)
            ]
            db.save_snapshot(
                account=identity,
                scraped_at=f"{day.isoformat()} 21:00:00",
                as_of=day.isoformat(),
                value=round(sum(h.value or 0.0 for h in holdings), 2),
                holdings=holdings,
            )

        db.shutdown_db()


#: Calendar months of invented cash flow, the current one included -- what
#: `stonksmith monarch -M cashflow` reads by default.
CASH_FLOW_MONTHS = 13

#: The invented household's spending, by Monarch category group, as a share
#: of a month's spending.
SPENDING_GROUPS: tuple[tuple[str, float], ...] = (
    ("Fixed Costs", 0.55),
    ("Guilt-Free", 0.25),
    ("Auto & Transport", 0.12),
    ("Health & Wellness", 0.08),
)


def write_cash_flow(workspace: Path, today: dt.date, seed: int = 1776) -> None:
    """
    Write a year of invented monthly cash flow into the Monarch database.

    Through BrokerDatabase first, so the file is the Monarch broker's database
    with its account tables in place, as a real one is -- a file holding only
    the cash-flow tables would be given them by the first reader to open it,
    and a read-only command would then have written.
    :param workspace: The workspace directory
    :param today: The date the months run up to
    :param seed: The random seed
    """

    from stonksmith.etc.broker_db import BrokerDatabase
    from stonksmith.etc.cashflow import Reading, build_months, save, window
    from stonksmith.etc.infrastructure import create_db_engine

    db = BrokerDatabase(
        db_engine=create_db_engine(db_path=workspace / "monarch.db"), broker="monarch"
    )
    rng = random.Random(f"{seed}-cash-flow")  # noqa: S311 -- not crypto
    start, _ = window(today, CASH_FLOW_MONTHS)
    income: dict[str, float] = {}
    spending: dict[tuple[str, str], float] = {}
    readings: list[Reading] = []
    worth: float = 180_000.0

    for offset in range(CASH_FLOW_MONTHS):
        index: int = start.year * 12 + start.month - 1 + offset
        month: dt.date = dt.date(index // 12, index % 12 + 1, 1)
        paid: float = 7_200.0 if month.month != 12 else 9_000.0
        spent: float = round(rng.uniform(5_200.0, 6_600.0), 2)

        if month.year == today.year and month.month == today.month:
            # Part of a month: most of the pay, a fraction of the spending.
            paid, spent = paid / 2, round(spent * today.day / 31, 2)

        income[month.isoformat()] = paid

        for name, share in SPENDING_GROUPS:
            spending[(month.isoformat(), name)] = round(spent * share, 2)

        readings.append(Reading(day=month.isoformat(), net_worth=round(worth, 2)))
        worth += paid - spent + rng.uniform(-1_500.0, 2_500.0)

    save(
        engine=db.db_engine,
        months=build_months(income=income, spending=spending, today=today),
        groups=spending,
        readings=readings,
        fetched_at=f"{today.isoformat()} 06:00:00",
    )
    db.shutdown_db()


def seed_home(home: Path, through: dt.date) -> None:
    """
    Lay down the config, the pay-table cache and the first stretch of history.
    :param home: The demo's HOME
    :param through: The last date of history to write now
    """

    root: Path = home / ".stonksmith"
    workspace: Path = root / "workspaces" / "default"
    workspace.mkdir(parents=True, exist_ok=True)
    config: Path = root / "stonksmith.conf"
    career: Career = Career.around(today=dt.datetime.now(tz=dt.UTC).date())
    config.write_text(
        CONFIG.format(
            fund=TSP_FUND,
            basd=career.basd,
            retire_on=career.retire_on,
            w3=career.w3,
            w4=career.w4,
            medical_on=career.medical_on,
        ),
        encoding="utf-8",
    )
    # Inside the state it vouches for, so replacing that state -- deleting it
    # and setting StonkSmith up for real in the same place -- removes it too.
    (root / MARKER).write_text("Built by stonksmith-demo. Safe to delete.\n")
    config.chmod(0o600)

    # The retirement projection prices High-3 from the DFAS page the TSP broker
    # caches. The demo has no network step, so it ships the copy the tests use:
    # a real published table, and nobody's pay.
    if FIXTURE_PAGE.exists():
        shutil.copy(FIXTURE_PAGE, root / PAY_PAGE)

    write_history(workspace=workspace, through=through)
    write_cash_flow(workspace=workspace, today=dt.datetime.now(tz=dt.UTC).date())


def run(home: Path, label: str, *args: str) -> int:
    """
    Run one of this package's modules with HOME pointed at the demo.
    :param home: The demo's HOME
    :param label: What to print above its output
    :param args: The module and its arguments, after ``python -m``
    :return: The exit status
    :rtype: int
    """

    # HOME alone is POSIX. ntpath.expanduser() reads USERPROFILE, then
    # HOMEDRIVE + HOMEPATH, and never HOME, so on Windows the children would
    # resolve ~ to the operator's real profile and render their real
    # portfolio under a banner calling it invented.
    drive, tail = os.path.splitdrive(str(home))
    env: dict[str, str] = {
        **os.environ,
        "HOME": str(home),
        "USERPROFILE": str(home),
        "HOMEDRIVE": drive,
        "HOMEPATH": tail,
        DEMO_ENV: str(home),
    }
    print(f"\n$ {label}", flush=True)
    return subprocess.run(  # noqa: S603 -- fixed argv, this interpreter
        [sys.executable, "-m", *args], env=env, check=False
    ).returncode


def main(argv: list[str] | None = None) -> int:
    """
    Build the demo home and run the read-only commands against it.
    :param argv: Arguments, for tests
    :return: 0 when every step ran, 1 otherwise
    :rtype: int
    """

    parser = argparse.ArgumentParser(
        prog="stonksmith-demo",
        description="Run StonkSmith against an invented household.",
    )
    parser.add_argument(
        "--out",
        type=Path,
        help="Directory to build the demo in (default: a new temporary one)",
    )
    parser.add_argument("--seed-only", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--through", help=argparse.SUPPRESS)
    asked = parser.parse_args(argv)

    if asked.seed_only:
        # The child side: HOME is already the demo's, so etc.paths agrees.
        through = dt.date.fromisoformat(asked.through)
        workspace = (
            Path(os.environ[DEMO_ENV]) / ".stonksmith" / "workspaces" / "default"
        )

        if (workspace.parent.parent / "stonksmith.conf").exists():
            write_history(workspace=workspace, through=through)
        else:
            seed_home(home=Path(os.environ[DEMO_ENV]), through=through)

        return 0

    home: Path = (
        asked.out or Path(tempfile.mkdtemp(prefix="stonksmith-demo-"))
    ).resolve()
    built: Path = home / ".stonksmith"
    if home == Path.home().resolve():
        # The real home, marked or not. Whatever the demo once built here, this
        # is where the operator's own workspace lives, and a rerun deletes the
        # .stonksmith it finds.
        print(
            f"[-] {home} is your home directory. Pick an empty directory, "
            "or leave --out off for a temporary one."
        )
        return 1

    if built.exists() and not (built / MARKER).exists():
        # Someone's real StonkSmith home -- `--out ~` is one keystroke away.
        # Seeding would add invented accounts beside real ones and every
        # command would then render both, under a banner calling it invented.
        print(
            f"[-] {home} already holds a StonkSmith home the demo did not build. "
            "Pick an empty directory, or leave --out off for a temporary one."
        )
        return 1

    if built.exists():
        # A directory the demo built before. Start it over rather than build on
        # it: the config's career dates are relative to the run that wrote
        # them, and today's snapshots and brief baseline from an earlier run
        # would leave both briefs with nothing new to say.
        shutil.rmtree(built)

    home.mkdir(parents=True, exist_ok=True)
    today: dt.date = dt.datetime.now(tz=dt.UTC).date()
    earlier: dt.date = today - dt.timedelta(days=BASELINE_DAYS_AGO)
    db: str = "stonksmith.etc.stonksmithdb"
    seed: str = "stonksmith.etc.demo"

    print(f"[*] Building an invented household in {home}")
    steps: list[int] = [
        run(
            home,
            f"(writing history through {earlier})",
            seed,
            "--seed-only",
            "--through",
            earlier.isoformat(),
        ),
        run(home, "stonksmithdb brief --no-open", db, "brief", "--no-open"),
        run(
            home,
            f"(writing the {BASELINE_DAYS_AGO} days since)",
            seed,
            "--seed-only",
            "--through",
            today.isoformat(),
        ),
        run(home, "stonksmithdb brief --no-open", db, "brief", "--no-open"),
        run(home, "stonksmithdb stale", db, "stale"),
        run(home, "stonksmithdb audit", db, "audit"),
        run(home, "stonksmithdb harvest", db, "harvest"),
        run(home, "stonksmithdb cashflow", db, "cashflow"),
        run(home, "stonksmithdb review", db, "review"),
    ]

    if (home / ".stonksmith" / PAY_PAGE).exists():
        steps.append(run(home, "stonksmithdb retirement", db, "retirement"))

    else:
        print(
            "\n[*] Skipping the retirement projection: it needs the DFAS pay "
            "page from tests/, which only a clone of the repository has."
        )

    reports: list[Path] = sorted((home / ".stonksmith" / "reports").glob("*.html"))
    print()

    if reports:
        print(f"[+] The brief: {reports[-1]}")

    # Name only what the demo wrote: --out may be a directory holding other
    # things, so "delete the directory" is not ours to say.
    leftovers: str = str(home) if asked.out is None else str(built)
    print(f"[*] Everything above is invented. Delete {leftovers} when done.")
    return 0 if not any(steps) else 1


if __name__ == "__main__":
    raise SystemExit(main())
