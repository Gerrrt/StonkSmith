# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""What Wealthfolio imports from the export adds up to what StonkSmith holds.

The export hands the portfolio to another program, so the failure worth
guarding against is not a crash. It is a file that imports cleanly and says
something different: an account short by the cash nobody wrote down, a
reinvested dividend counted twice, a withholding read as a purchase because
"FOREIGN" contains "REI", or one account's file silently overwriting
another's because their names reduce to the same filename.

So the invariants:

* a snapshot's positions plus its ``$CASH`` row are the account's balance, and
  a holding with no symbol is counted as cash rather than dropped;
* positions of one symbol are one row, with a cost only when every part had one;
* movement types map by whole word, in an order where tax and fees win; a
  reinvestment is a plain BUY; a stock dividend, split or transfer is left out
  and counted, never guessed;
* a contribution that bought units is a deposit and a buy;
* every number is plain decimal text Wealthfolio parses;
* filenames carry no path and never collide;
* files are owner-only and written through no symlink, an account with no
  movements gets no activities file, and the printout carries no dollar figure;
* a broker that would not open fails the command.
"""

import csv
import datetime as dt
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from home_isolation import isolated_home_env
from stonksmith.etc.demo import seed_home, write_history
from stonksmith.etc.portfolio import AccountRow, HoldingRow, Portfolio, TransactionRow
from stonksmith.etc.wealthfolio import (
    ACTIVITY_COLUMNS,
    CASH_SYMBOL,
    HOLDINGS_COLUMNS,
    activity_rows,
    build_export,
    holdings_rows,
    kind_of,
    number,
    report,
    run,
    stem_of,
    write_export,
)


def account(
    value: float | None, key: str = "brk-1", name: str = "Brokerage"
) -> AccountRow:
    """One account."""

    return AccountRow(
        broker="snaptrade",
        source="Schwab",
        account=name,
        account_key=key,
        value=value,
        as_of="2026-12-07",
        scraped_at="2026-12-08T06:00:00",
    )


def held(
    symbol: str | None,
    units: float | None,
    value: float,
    cost: float | None = None,
    key: str = "brk-1",
) -> HoldingRow:
    """One position."""

    return HoldingRow(
        broker="snaptrade",
        source="Schwab",
        account="Brokerage",
        account_key=key,
        symbol=symbol,
        units=units,
        value=value,
        cost_basis=cost,
    )


def moved(
    tx_type: str,
    value: float | None,
    symbol: str | None = None,
    units: float | None = None,
    price: float | None = None,
    on: str | None = "2026-11-02",
) -> TransactionRow:
    """One movement."""

    return TransactionRow(
        broker="snaptrade",
        source="Schwab",
        account="Brokerage",
        account_key="brk-1",
        tx_type=tx_type,
        symbol=symbol,
        units=units,
        price=price,
        value=value,
        traded_on=on,
    )


class Snapshot(unittest.TestCase):
    def test_positions_plus_cash_are_the_balance(self) -> None:
        rows, notes = holdings_rows(
            account=account(value=10_000.0),
            positions=[
                held("VTI", 20.0, 6_000.0, cost=5_000.0),
                held("BND", 40.0, 3_000.0, cost=3_200.0),
            ],
        )

        self.assertEqual(notes, [])
        self.assertEqual(
            rows,
            [
                ["2026-12-07", "BND", "40", "80", "USD"],
                ["2026-12-07", "VTI", "20", "250", "USD"],
                ["2026-12-07", CASH_SYMBOL, "1000", "", "USD"],
            ],
        )

    def test_a_position_with_no_symbol_is_cash_not_nothing(self) -> None:
        rows, notes = holdings_rows(
            account=account(value=5_000.0),
            positions=[held("VTI", 10.0, 3_000.0), held(None, None, 2_000.0)],
        )

        self.assertEqual(rows[-1][1:3], [CASH_SYMBOL, "2000"])
        self.assertTrue(any("cash at its value" in note for note in notes))

    def test_a_balance_with_no_positions_is_all_cash(self) -> None:
        rows, _ = holdings_rows(account=account(value=1_234.5), positions=[])

        self.assertEqual(rows, [["2026-12-07", CASH_SYMBOL, "1234.5", "", "USD"]])

    def test_nothing_known_writes_nothing_and_says_so(self) -> None:
        rows, notes = holdings_rows(account=account(value=None), positions=[])

        self.assertEqual(rows, [])
        self.assertTrue(any("nothing was written" in note for note in notes))

    def test_one_symbol_is_one_row_and_its_cost_needs_every_part(self) -> None:
        rows, _ = holdings_rows(
            account=account(value=None),
            positions=[
                held("G Fund", 100.0, 1_900.0, cost=1_500.0),
                held("G Fund", 10.0, 190.0),
                held("VTI", 1.0, 300.0, cost=200.0),
                held("VTI", 3.0, 900.0, cost=700.0),
            ],
        )

        by_symbol = {row[1]: row for row in rows}
        self.assertEqual(by_symbol["G Fund"][2:4], ["110", ""])
        self.assertEqual(by_symbol["VTI"][2:4], ["4", "225"])

    def test_more_held_than_the_balance_writes_no_negative_cash(self) -> None:
        rows, notes = holdings_rows(
            account=account(value=100.0), positions=[held("VTI", 1.0, 300.0)]
        )

        self.assertNotIn(CASH_SYMBOL, [row[1] for row in rows])
        self.assertTrue(any("more than its balance" in note for note in notes))

    def test_the_run_date_stands_in_when_the_source_gave_none(self) -> None:
        undated = AccountRow(
            broker="tsp",
            source="tsp",
            account="TSP",
            account_key="t",
            value=10.0,
            scraped_at="2026-12-08T06:00:00",
        )

        rows, _ = holdings_rows(account=undated, positions=[])

        self.assertEqual(rows[0][0], "2026-12-08")


class Movements(unittest.TestCase):
    def test_types_map_by_whole_word_and_tax_and_fees_win(self) -> None:
        cases = {
            "BUY": "BUY",
            "SELL": "SELL",
            "REI": "BUY",
            "Dividend Reinvestment": "BUY",
            "DIVIDEND": "DIVIDEND",
            "Dividend Tax": "TAX",
            "FOREIGN TAX": "TAX",
            "FOREIGN": None,
            "Contribution Fee": "FEE",
            "CONTRIBUTION": "DEPOSIT",
            "WITHDRAWAL": "WITHDRAWAL",
            "INTEREST": "INTEREST",
            "STOCK_DIVIDEND": None,
            "SPLIT": None,
            "TRANSFER": None,
            "OPTIONEXPIRATION": None,
            "": None,
            None: None,
        }

        for tx_type, expected in cases.items():
            with self.subTest(tx_type=tx_type):
                self.assertEqual(kind_of(tx_type=tx_type), expected)

    def test_a_buy_is_positive_with_its_price(self) -> None:
        rows, reason = activity_rows(
            moved("BUY", -1_000.0, symbol="VTI", units=4.0, price=250.0)
        )

        self.assertIsNone(reason)
        self.assertEqual(
            rows, [["2026-11-02", "VTI", "4", "BUY", "250", "USD", "", "1000"]]
        )

    def test_a_trade_with_no_price_takes_it_from_the_amount(self) -> None:
        rows, _ = activity_rows(moved("SELL", 900.0, symbol="VTI", units=-3.0))

        self.assertEqual(rows[0][2:5], ["3", "SELL", "300"])

    def test_a_contribution_that_bought_units_is_a_deposit_and_a_buy(self) -> None:
        rows, _ = activity_rows(
            moved("Contribution", 500.0, symbol="PORT2030", units=20.0, price=25.0)
        )

        self.assertEqual([row[3] for row in rows], ["DEPOSIT", "BUY"])
        self.assertEqual(rows[0][7], "500")
        self.assertEqual(rows[0][1], "")

    def test_a_cash_contribution_is_one_deposit(self) -> None:
        rows, _ = activity_rows(moved("CONTRIBUTION", 250.0))

        self.assertEqual(
            rows, [["2026-11-02", "", "", "DEPOSIT", "", "USD", "", "250"]]
        )

    def test_a_dividend_keeps_its_symbol(self) -> None:
        rows, _ = activity_rows(moved("DIVIDEND", 12.34, symbol="VTI"))

        self.assertEqual(rows[0][1], "VTI")
        self.assertEqual(rows[0][7], "12.34")

    def test_what_cannot_be_said_right_is_left_out_with_a_reason(self) -> None:
        cases = [
            moved("STOCK_DIVIDEND", 0.0, symbol="VTI", units=1.0),
            moved("BUY", -10.0, symbol=None, units=1.0),
            moved("DIVIDEND", None, symbol="VTI"),
            moved("BUY", -10.0, symbol="VTI", units=1.0, on=None),
        ]

        for movement in cases:
            with self.subTest(tx_type=movement.tx_type):
                rows, reason = activity_rows(movement)
                self.assertEqual(rows, [])
                self.assertIsNotNone(reason)


class Text(unittest.TestCase):
    def test_numbers_are_plain_decimals(self) -> None:
        self.assertEqual(number(1e-07), "0.0000001")
        self.assertEqual(number(1234567.5), "1234567.5")
        self.assertEqual(number(-0.0), "0")
        self.assertEqual(number(2.0), "2")

    def test_filenames_carry_no_path_and_never_collide(self) -> None:
        taken: set[str] = set()

        first = stem_of(label="../Schwab / IRA", taken=taken)
        second = stem_of(label="Schwab / IRA!", taken=taken)
        empty = stem_of(label="///", taken=taken)

        self.assertEqual(first, "schwab-ira")
        self.assertEqual(second, "schwab-ira-2")
        self.assertEqual(empty, "account")

        for stem in (first, second, empty):
            self.assertRegex(stem, r"^[a-z0-9-]+$")

    def test_headers_are_wealthfolios_own_field_names(self) -> None:
        # From wealthfolio.app/docs/guide/csv-import: named exactly as its
        # fields, so its importer maps them without a mapping step.
        self.assertEqual(
            HOLDINGS_COLUMNS, ("date", "symbol", "quantity", "avgCost", "currency")
        )
        self.assertEqual(
            ACTIVITY_COLUMNS[:5],
            ("date", "symbol", "quantity", "activityType", "unitPrice"),
        )


def portfolio(unreadable: tuple[tuple[str, str], ...] = ()) -> Portfolio:
    """Two accounts, one with movements."""

    return Portfolio(
        accounts=(
            account(value=10_000.0),
            account(value=2_500.0, key="roth-1", name="Roth IRA"),
        ),
        holdings=(
            held("VTI", 20.0, 6_000.0, cost=5_000.0),
            held("VXUS", 40.0, 2_400.0, key="roth-1"),
        ),
        transactions=(
            moved("BUY", -5_000.0, symbol="VTI", units=20.0, price=250.0),
            moved("SPLIT", 0.0, symbol="VTI", units=20.0),
        ),
        unreadable=unreadable,
    )


class Files(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.directory = Path(self._tmp.name) / "out"

    def test_files_are_owner_only_and_parse_back(self) -> None:
        written = write_export(build_export(portfolio()), directory=self.directory)

        self.assertEqual(
            sorted(path.name for path in written),
            [
                "schwab-brokerage.activities.csv",
                "schwab-brokerage.holdings.csv",
                "schwab-roth-ira.holdings.csv",
            ],
        )
        self.assertEqual(stat.S_IMODE(self.directory.stat().st_mode), 0o700)

        for path in written:
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

        with (self.directory / "schwab-brokerage.holdings.csv").open() as handle:
            rows = list(csv.DictReader(handle))

        total = sum(
            float(row["quantity"]) * (300.0 if row["symbol"] == "VTI" else 1.0)
            for row in rows
        )
        self.assertAlmostEqual(total, 10_000.0)

    def test_a_planted_symlink_is_not_followed(self) -> None:
        self.directory.mkdir()
        target = Path(self._tmp.name) / "victim"
        target.write_text("untouched")
        (self.directory / "schwab-brokerage.holdings.csv").symlink_to(target)

        if not hasattr(os, "O_NOFOLLOW"):
            self.skipTest("no O_NOFOLLOW on this platform")

        with self.assertRaises(OSError):
            write_export(build_export(portfolio()), directory=self.directory)

        self.assertEqual(target.read_text(), "untouched")

    def test_the_printout_counts_and_never_states_money(self) -> None:
        lines, failed = run(portfolio=portfolio(), directory=self.directory)

        self.assertFalse(failed)
        # The first line names the directory, whose random name is not money.
        text = "\n".join(lines[1:])
        self.assertIn("1 movement left out", text)
        self.assertNotRegex(text, re.compile(r"\$|10000|2500|5000"))

    def test_an_unreadable_broker_fails_the_run(self) -> None:
        lines, failed = run(
            portfolio=portfolio(unreadable=(("tsp", "file is not a database"),)),
            directory=self.directory,
        )

        self.assertTrue(failed)
        self.assertTrue(any("tsp could not be read" in line for line in lines))

    def test_an_unwritable_directory_fails_the_run(self) -> None:
        blocker = Path(self._tmp.name) / "file"
        blocker.write_text("")

        lines, failed = run(portfolio=portfolio(), directory=blocker / "out")

        self.assertTrue(failed)
        self.assertIn("Could not write", lines[0])

    def test_an_empty_workspace_says_so(self) -> None:
        lines = report(build_export(Portfolio()), directory=self.directory)

        self.assertIn("holds no accounts", lines[-1])


def survey(home: Path) -> dict[str, tuple[int, bytes]]:
    """Every file under the home, with its modification time and contents."""

    return {
        str(path.relative_to(home)): (path.stat().st_mtime_ns, path.read_bytes())
        for path in sorted(home.rglob("*"))
        if path.is_file()
    }


class Shell(unittest.TestCase):
    """The command writes its files and nothing else, as STATE_ONLY_COMMANDS says."""

    def test_the_command_writes_only_its_export(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            home = Path(name)
            today = dt.datetime.now(tz=dt.UTC).date()
            seed_home(home=home, through=today)
            write_history(
                workspace=home / ".stonksmith" / "workspaces" / "default",
                through=today,
            )
            before = survey(home)

            done = subprocess.run(
                [sys.executable, "-m", "stonksmith.etc.stonksmithdb", "wealthfolio"],
                env=isolated_home_env(str(home)),
                capture_output=True,
                text=True,
                check=False,
            )

            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            after = survey(home)
            changed = sorted(
                path
                for path in after.keys() | before.keys()
                if before.get(path) != after.get(path)
            )

            self.assertTrue(changed)
            for path in changed:
                self.assertTrue(
                    path.startswith(".stonksmith/exports/wealthfolio/"), path
                )

            export = home / ".stonksmith" / "exports" / "wealthfolio"
            self.assertEqual(stat.S_IMODE(export.stat().st_mode), 0o700)


if __name__ == "__main__":
    unittest.main()
