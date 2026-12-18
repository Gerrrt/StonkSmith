# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""A symbol with no space in it is not always a ticker.

The export tells a fund from a listing by a space in its name: TSP's
``L 2050`` has one and no exchange ticker does. Three kinds of symbol break
that, and the first live push found all three in one workspace:

* a 529 portfolio's number (``52901``) and a 401(k) plan's fund code
  (``P4Q2``) are funds no exchange lists, so Wealthfolio's importer can never
  confirm them and every push of the account stopped on them;
* Fidelity's ``FCASH`` is the account's cash sweep, not a security at all.

So the invariants:

* a symbol ``[WEALTHFOLIO] hand_priced`` names is pushed as a hand-priced fund,
  created in Wealthfolio when it holds none, and by its asset id when it does;
* a symbol ``[WEALTHFOLIO] cash`` names is folded into the ``$CASH`` row, so
  the snapshot still adds up to the balance and the sweep is never a position;
* case does not matter in either list, and the command reads both.
"""

import configparser
import csv
import datetime as dt
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from home_isolation import isolated_home_env
from stonksmith.etc.demo import seed_home, write_history
from stonksmith.etc.portfolio import AccountRow, HoldingRow, Portfolio
from stonksmith.etc.wealthfolio import CASH_SYMBOL, AccountExport, build_export
from stonksmith.etc.wealthfolio_push import McpError, Stored, snapshot_arguments

DATE = "2026-12-17"


def account(value: float | None) -> AccountRow:
    """A Fidelity account."""

    return AccountRow(
        broker="snaptrade",
        source="Fidelity",
        account="Joint",
        account_key="fid-1",
        value=value,
        as_of=DATE,
        scraped_at=f"{DATE}T06:00:00",
    )


def held(symbol: str, units: float, value: float) -> HoldingRow:
    """One position in it."""

    return HoldingRow(
        broker="snaptrade",
        source="Fidelity",
        account="Joint",
        account_key="fid-1",
        symbol=symbol,
        units=units,
        value=value,
        cost_basis=None,
    )


def portfolio(*positions: HoldingRow, value: float | None = 1500.0) -> Portfolio:
    """The account and these positions."""

    return Portfolio(
        accounts=(account(value),), holdings=tuple(positions), transactions=()
    )


def plan(symbol: str, hand_priced: frozenset[str] = frozenset()) -> AccountExport:
    """A 401(k) holding one fund code, and nothing else."""

    return AccountExport(
        label="Fidelity / Joint",
        stem="fidelity-joint",
        holdings=[[DATE, symbol, "12.5", "", "USD"]],
        hand_priced=hand_priced,
    )


class ACashSweepIsCash(unittest.TestCase):
    def test_the_sweep_is_folded_into_the_cash_row(self) -> None:
        export = build_export(
            portfolio=portfolio(
                held("FSKAX", 5, 1000.0), held("FCASH", 400, 400.0), value=1500.0
            ),
            cash=["fcash"],
        )
        rows = export.accounts[0].holdings

        self.assertNotIn("FCASH", [row[1] for row in rows])
        self.assertEqual(
            [row[1:3] for row in rows], [["FSKAX", "5"], [CASH_SYMBOL, "500"]]
        )
        self.assertNotIn("FCASH", export.accounts[0].prices)

    def test_without_the_setting_it_stays_a_position(self) -> None:
        export = build_export(
            portfolio=portfolio(held("FCASH", 400, 400.0), value=400.0)
        )

        self.assertEqual([row[1] for row in export.accounts[0].holdings], ["FCASH"])

    def test_a_balance_the_source_left_out_is_still_the_sweep(self) -> None:
        export = build_export(
            portfolio=portfolio(
                held("FSKAX", 5, 1000.0), held("FCASH", 400, 400.0), value=None
            ),
            cash=["FCASH"],
        )

        self.assertEqual(
            [row[1:3] for row in export.accounts[0].holdings],
            [["FSKAX", "5"], [CASH_SYMBOL, "400"]],
        )


class APlanCodeIsHandPriced(unittest.TestCase):
    def test_it_is_described_as_a_new_fund_when_wealthfolio_has_none(self) -> None:
        arguments = snapshot_arguments(
            account=plan("P4Q2", hand_priced=frozenset({"P4Q2"})),
            account_id="acc-401k",
            stored=Stored(assets={}),
        )

        (position,) = arguments["positions"]
        self.assertEqual(position["symbol"], "P4Q2")
        self.assertEqual(position["quoteMode"], "MANUAL")
        self.assertNotIn("assetId", position)

    def test_without_the_setting_it_still_waits_for_an_import(self) -> None:
        with self.assertRaisesRegex(McpError, "P4Q2"):
            snapshot_arguments(
                account=plan("P4Q2"), account_id="acc-401k", stored=Stored(assets={})
            )

    def test_once_wealthfolio_holds_it_the_asset_id_is_used(self) -> None:
        arguments = snapshot_arguments(
            account=plan("p4q2", hand_priced=frozenset({"P4Q2"})),
            account_id="acc-401k",
            stored=Stored(assets={"P4Q2": ("asset-p4q2", 9.5)}),
        )

        self.assertEqual(
            arguments["positions"],
            [{"assetId": "asset-p4q2", "quantity": 12.5, "averageCost": 9.5}],
        )

    def test_the_export_carries_the_list_and_says_it_needs_a_price(self) -> None:
        export = build_export(
            portfolio=portfolio(held("52901", 40, 1500.0)), hand_priced=[" 52901 "]
        )

        self.assertEqual(export.accounts[0].hand_priced, frozenset({"52901"}))
        self.assertTrue(
            any("manual price" in note for note in export.accounts[0].notes)
        )
        self.assertEqual(export.accounts[0].prices, {"52901": 37.5})


class TheSettings(unittest.TestCase):
    def test_each_is_one_symbol_per_line(self) -> None:
        from stonksmith.etc.config import (
            get_wealthfolio_cash,
            get_wealthfolio_hand_priced,
        )

        parser = configparser.ConfigParser()
        parser.read_string(
            "[WEALTHFOLIO]\nhand_priced =\n    52901\n\n    P4Q2\ncash =\n    FCASH\n"
        )

        with mock.patch("stonksmith.etc.config.get_config", return_value=parser):
            self.assertEqual(get_wealthfolio_hand_priced(), ["52901", "P4Q2"])
            self.assertEqual(get_wealthfolio_cash(), ["FCASH"])

        with mock.patch(
            "stonksmith.etc.config.get_config",
            return_value=configparser.ConfigParser(),
        ):
            self.assertEqual(get_wealthfolio_hand_priced(), [])
            self.assertEqual(get_wealthfolio_cash(), [])

    def test_the_command_reads_them(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            home = Path(name)
            today = dt.datetime.now(tz=dt.UTC).date()
            seed_home(home=home, through=today)
            write_history(
                workspace=home / ".stonksmith" / "workspaces" / "default",
                through=today,
            )
            config = home / ".stonksmith" / "stonksmith.conf"
            config.write_text(config.read_text() + "\n[WEALTHFOLIO]\ncash =\n    bnd\n")
            out = home / "out"

            done = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "stonksmith.etc.stonksmithdb",
                    "wealthfolio",
                    str(out),
                ],
                env=isolated_home_env(str(home)),
                capture_output=True,
                text=True,
                check=False,
            )

            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            symbols = [
                row["symbol"]
                for path in out.glob("*.holdings.csv")
                for row in csv.DictReader(path.read_text().splitlines())
            ]
            self.assertIn("VTI", symbols)
            self.assertNotIn("BND", symbols)


if __name__ == "__main__":
    unittest.main()
