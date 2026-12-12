# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""The Wealthfolio dashboard is worth what the portfolio is worth, every day.

``wealthfolio --push`` saved each account's units into Wealthfolio, and
Wealthfolio priced them. That is right for a ticker and wrong for everything
else: TSP's ``C Fund`` and ``L 2050`` and a 529 portfolio have no price
Wealthfolio can fetch, so it showed the first price it was ever given, forever,
and the dashboard drifted from the portfolio a little more every night without
a word. Worse, the push refused any account whose symbols Wealthfolio did not
already hold, so TSP could reach the dashboard only through a hand import of a
fund code that the importer then had to be told was not a ticker.

So the push now:

* creates a fund that is not a ticker as a hand-priced asset the first time it
  sees it, so an account of such funds and cash needs no import by hand, even
  into an account with no snapshot at all;
* still refuses a new **ticker**, which needs an exchange that only
  Wealthfolio's importer confirms;
* saves StonkSmith's unit price for every asset Wealthfolio says it prices by
  hand, on the snapshot's date, replacing whatever other price that day holds;
* never saves a price for a market asset, whose provider's prices a manual
  quote would freeze;
* calls no price tool at all for an account with no hand-priced asset, so a
  token made before this change keeps working for it;
* reports a refused price as a failure after a saved snapshot, never as
  success, and names the scope when the token lacks it;
* lists the workspace accounts no mapping names, so "every account" is
  something the printout shows rather than something assumed.

The fake server answers as Wealthfolio's tools do, from their source
(crates/agent-tools in Wealthfolio's repository, December 2026).
"""

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

import httpx

from stonksmith.etc.portfolio import HoldingRow
from stonksmith.etc.wealthfolio import AccountExport, Export, is_ticker, unit_prices
from stonksmith.etc.wealthfolio_push import QUOTE_BATCH, run_push, save_quotes

TOKEN = "wfpat_test_token_not_real"

TSP = "TSP / Thrift Savings Plan"
BROKERAGE = "Schwab / Brokerage"
DATE = "2026-12-10"


def holding(symbol: str | None, units: float | None, value: float | None) -> HoldingRow:
    """One position, with only what the price needs."""

    return HoldingRow(
        broker="tsp",
        source="tsp",
        account="Thrift Savings Plan",
        account_key="tsp",
        symbol=symbol,
        units=units,
        value=value,
    )


def tsp_export(**extra: AccountExport) -> Export:
    """TSP holding two funds and no cash, with StonkSmith's unit prices."""

    tsp = AccountExport(
        label=TSP,
        stem="tsp-thrift-savings-plan",
        holdings=[
            [DATE, "C Fund", "100", "80", "USD"],
            [DATE, "L 2050", "50", "", "USD"],
        ],
        prices={"C Fund": 101.25, "L 2050": 30.5},
    )

    return Export(accounts=(tsp, *extra.values()))


class FakeWealthfolio:
    """Wealthfolio's MCP server, holding assets in accounts by name."""

    def __init__(
        self,
        accounts: dict[str, str] | None = None,
        stored: dict[str, list[dict[str, Any]]] | None = None,
        modes: dict[str, str] | None = None,
        outcomes: dict[str, str] | None = None,
        quote_error: str | None = None,
    ) -> None:
        #: Wealthfolio account name to id.
        self.accounts = accounts if accounts is not None else {"TSP": "acc-tsp"}
        #: Account id to the positions its newest snapshot holds.
        self.stored = stored if stored is not None else {}
        #: Asset id to its quote mode. A created asset is MANUAL.
        self.modes = modes if modes is not None else {}
        #: Asset id to the preview's outcome for its quote; "create" otherwise.
        self.outcomes = outcomes or {}
        self.quote_error = quote_error
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def snapshot_saved(self, args: dict[str, Any]) -> None:
        """Store a committed snapshot, creating any new asset it describes."""

        positions: list[dict[str, Any]] = []

        for position in args["positions"]:
            asset_id = position.get("assetId")

            if asset_id is None:
                asset_id = "new-" + position["symbol"].lower().replace(" ", "-")
                self.modes[asset_id] = position["quoteMode"]
                symbol = position["symbol"]

            else:
                symbol = next(
                    stored["symbol"]
                    for stored in self.stored.get(args["accountId"], [])
                    if stored["assetId"] == asset_id
                )

            positions.append(
                {"assetId": asset_id, "symbol": symbol, "averageCost": "0"}
            )

        self.stored[args["accountId"]] = positions

    def tool(self, name: str, args: dict[str, Any]) -> Any:
        self.calls.append((name, args))

        if name == "get_accounts":
            return {
                "accounts": [
                    {"id": i, "name": n, "trackingMode": "HOLDINGS", "provider": None}
                    for n, i in self.accounts.items()
                ]
            }

        if name == "get_holdings_snapshots" and "date" not in args:
            held = self.stored.get(args["accountId"])
            return {"snapshots": [{"date": "2026-12-01"}] if held else []}

        if name == "get_holdings_snapshots":
            return {"positions": self.stored.get(args["accountId"], []), "cash": []}

        if name == "prepare_holdings_snapshot":
            return {
                "ready": True,
                "errors": [],
                "summary": {"added": 0, "changed": 0, "unchanged": 0, "removed": 0},
            }

        if name == "commit_holdings_snapshot":
            self.snapshot_saved(args)
            return {"committed": True}

        if name == "get_asset":
            return {
                "asset": {
                    "assetId": args["assetId"],
                    "quoteMode": self.modes.get(args["assetId"], "MARKET"),
                    "quoteCurrency": "USD",
                }
            }

        if name in ("prepare_quote_import", "commit_quote_import"):
            return self.quotes(name, args)

        raise AssertionError(f"unexpected tool {name}")

    def quotes(self, name: str, args: dict[str, Any]) -> Any:
        if self.quote_error:
            raise PermissionError(self.quote_error)

        rows = []

        for index, quote in enumerate(args["quotes"]):
            outcome = self.outcomes.get(quote["assetId"], "create")

            if outcome == "conflict" and quote.get("overwrite"):
                outcome = "update"

            rows.append(
                {
                    "index": index,
                    "assetId": quote["assetId"],
                    "outcome": outcome,
                    "errors": ["unknown asset"] if outcome == "invalid" else [],
                }
            )

        if name == "prepare_quote_import":
            return {"rows": rows}

        ok = all(row["outcome"] in ("create", "update", "skip") for row in rows)
        return {
            "committed": ok,
            "saved": sum(row["outcome"] != "skip" for row in rows) if ok else 0,
            "rows": rows,
            "message": "" if ok else "a row was refused",
        }

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"server": "wealthfolio-mcp"})

        body: dict[str, Any] = json.loads(request.content)

        if "id" not in body:
            return httpx.Response(202)

        if body["method"] == "initialize":
            return httpx.Response(
                200, json={"jsonrpc": "2.0", "id": body["id"], "result": {}}
            )

        try:
            payload = self.tool(body["params"]["name"], body["params"]["arguments"])
            result: dict[str, Any] = {
                "content": [{"type": "text", "text": json.dumps(payload)}]
            }

        except PermissionError as e:
            result = {"isError": True, "content": [{"type": "text", "text": str(e)}]}

        return httpx.Response(
            200, json={"jsonrpc": "2.0", "id": body["id"], "result": result}
        )

    def factory(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handle))

    def called(self, name: str) -> list[dict[str, Any]]:
        return [args for tool, args in self.calls if tool == name]


class PushCase(unittest.TestCase):
    """A trusted lock file, and a push against a fake Wealthfolio."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.lock = Path(tmp.name) / "mcp.lock"
        self.lock.write_text(json.dumps({"lockFileVersion": 1, "port": 8640, "pid": 7}))
        self.lock.chmod(0o600)

    def push(
        self,
        server: FakeWealthfolio,
        export: Export | None = None,
        mapping: dict[str, str] | None = None,
    ) -> tuple[str, bool]:
        lines, failed = run_push(
            export=export or tsp_export(),
            mapping=mapping if mapping is not None else {TSP: "TSP"},
            token=TOKEN,
            lock=self.lock,
            http_factory=server.factory,
            alive=lambda pid: True,
        )
        return "\n".join(lines), failed


class AFundThatIsNotATickerNeedsNoHandImport(PushCase):
    def test_tsp_is_pushed_into_an_empty_account(self) -> None:
        server = FakeWealthfolio()
        text, failed = self.push(server)

        self.assertFalse(failed, text)
        (saved,) = server.called("commit_holdings_snapshot")
        self.assertEqual(
            saved["positions"],
            [
                {
                    "symbol": "C Fund",
                    "name": "C Fund",
                    "quoteCcy": "USD",
                    "instrumentType": "MUTUAL_FUND",
                    "quoteMode": "MANUAL",
                    "quantity": 100.0,
                    "averageCost": 80.0,
                },
                {
                    "symbol": "L 2050",
                    "name": "L 2050",
                    "quoteCcy": "USD",
                    "instrumentType": "MUTUAL_FUND",
                    "quoteMode": "MANUAL",
                    "quantity": 50.0,
                },
            ],
        )
        self.assertIn("2 new hand-priced funds", text)

    def test_a_new_ticker_still_stops_the_account(self) -> None:
        export = tsp_export()
        export.accounts[0].holdings.append([DATE, "VTI", "1", "200", "USD"])
        server = FakeWealthfolio()
        text, failed = self.push(server, export=export)

        self.assertTrue(failed)
        self.assertIn("VTI", text)
        self.assertIn("import its holdings file", text)
        self.assertEqual(server.called("prepare_holdings_snapshot"), [])

    def test_only_a_name_with_a_space_is_not_a_ticker(self) -> None:
        for symbol in ("VTI", "BRK.B", "SWX", "^GSPC"):
            self.assertTrue(is_ticker(symbol), symbol)

        for symbol in ("C Fund", "L 2050", "Aggressive\tGrowth"):
            self.assertFalse(is_ticker(symbol), symbol)


class EveryHandPricedFundIsPricedEachDay(PushCase):
    def test_a_created_fund_gets_stonksmiths_price_on_the_snapshot_date(self) -> None:
        server = FakeWealthfolio()
        text, failed = self.push(server)

        self.assertFalse(failed, text)
        (committed,) = server.called("commit_quote_import")
        self.assertEqual(
            committed["quotes"],
            [
                {
                    "assetId": "new-c-fund",
                    "date": DATE,
                    "price": 101.25,
                    "currency": "USD",
                },
                {
                    "assetId": "new-l-2050",
                    "date": DATE,
                    "price": 30.5,
                    "currency": "USD",
                },
            ],
        )
        self.assertIn("2 hand-priced (2 new prices)", text)

    def test_another_price_that_day_is_replaced_not_left_in_conflict(self) -> None:
        # The first price Wealthfolio took from the average cost, or a figure
        # StonkSmith has since revised: either way the push's price wins.
        server = FakeWealthfolio(outcomes={"new-c-fund": "conflict"})
        text, failed = self.push(server)

        self.assertFalse(failed, text)
        (committed,) = server.called("commit_quote_import")
        self.assertTrue(committed["quotes"][0]["overwrite"])
        self.assertNotIn("overwrite", committed["quotes"][1])

    def test_a_market_asset_is_never_quoted(self) -> None:
        server = FakeWealthfolio(
            stored={
                "acc-tsp": [{"assetId": "a-vti", "symbol": "VTI", "averageCost": "1"}]
            },
        )
        export = Export(
            accounts=(
                AccountExport(
                    label=TSP,
                    stem="tsp",
                    holdings=[[DATE, "VTI", "10", "200", "USD"]],
                    prices={"VTI": 250.0},
                ),
            )
        )
        text, failed = self.push(server, export=export)

        self.assertFalse(failed, text)
        self.assertEqual(len(server.called("get_asset")), 1)
        self.assertEqual(server.called("prepare_quote_import"), [])
        self.assertEqual(server.called("commit_quote_import"), [])

    def test_a_fund_the_importer_made_manual_is_priced_whatever_it_is_called(
        self,
    ) -> None:
        # A 529 code with no space reads as a ticker, so it was imported by
        # hand; once Wealthfolio says it is priced by hand, the push prices it.
        server = FakeWealthfolio(
            stored={
                "acc-tsp": [{"assetId": "a-swx", "symbol": "SWX", "averageCost": "1"}]
            },
            modes={"a-swx": "MANUAL"},
        )
        export = Export(
            accounts=(
                AccountExport(
                    label=TSP,
                    stem="tsp",
                    holdings=[[DATE, "SWX", "10", "", "USD"]],
                    prices={"SWX": 12.5},
                ),
            )
        )
        text, failed = self.push(server, export=export)

        self.assertFalse(failed, text)
        (committed,) = server.called("commit_quote_import")
        self.assertEqual(committed["quotes"][0]["assetId"], "a-swx")

    def test_an_account_without_prices_asks_nothing_more(self) -> None:
        # So a token without Market data (write) keeps working for it.
        server = FakeWealthfolio()
        export = tsp_export()
        export.accounts[0].prices.clear()
        text, failed = self.push(server, export=export)

        self.assertFalse(failed, text)
        self.assertEqual(server.called("get_asset"), [])
        self.assertEqual(server.called("prepare_quote_import"), [])

    def test_a_refused_price_fails_the_run_after_the_snapshot(self) -> None:
        server = FakeWealthfolio(outcomes={"new-l-2050": "invalid"})
        text, failed = self.push(server)

        self.assertTrue(failed)
        self.assertEqual(len(server.called("commit_holdings_snapshot")), 1)
        self.assertEqual(server.called("commit_quote_import"), [])
        self.assertIn("prices were not saved", text)
        self.assertIn("unknown asset", text)

    def test_a_token_without_the_scope_is_named(self) -> None:
        server = FakeWealthfolio(quote_error="missing scope: market-data:write")
        text, failed = self.push(server)

        self.assertTrue(failed)
        self.assertIn("Market data (write)", text)

    def test_a_long_list_is_sent_in_batches_wealthfolio_accepts(self) -> None:
        server = FakeWealthfolio()

        class Client:
            def call_tool(self, name: str, args: dict[str, Any]) -> Any:
                return server.tool(name, args)

        rows = [
            {"assetId": f"a-{n}", "date": DATE, "price": 1.0, "currency": "USD"}
            for n in range(QUOTE_BATCH + 1)
        ]

        self.assertEqual(save_quotes(client=Client(), rows=rows), QUOTE_BATCH + 1)  # type: ignore[arg-type]
        self.assertEqual(
            [len(args["quotes"]) for args in server.called("commit_quote_import")],
            [QUOTE_BATCH, 1],
        )

    def test_the_printout_states_no_price_or_quantity(self) -> None:
        text, _ = self.push(FakeWealthfolio())

        for figure in ("101.25", "30.5", "100.0", "80"):
            self.assertNotIn(figure, text)


class EveryAccountIsAccountedFor(PushCase):
    def test_an_account_no_mapping_names_is_listed_and_is_not_a_failure(self) -> None:
        other = AccountExport(
            label=BROKERAGE, stem="schwab", holdings=[[DATE, "$CASH", "1", "", "USD"]]
        )
        text, failed = self.push(FakeWealthfolio(), export=tsp_export(other=other))

        self.assertFalse(failed, text)
        self.assertIn(
            f"1 account not named under [WEALTHFOLIO] accounts, so not in the "
            f"dashboard: {BROKERAGE}",
            text,
        )

    def test_with_every_account_named_nothing_is_listed(self) -> None:
        text, _ = self.push(FakeWealthfolio())

        self.assertNotIn("not named", text)


class TheExportCarriesEachFundsUnitPrice(unittest.TestCase):
    def test_parts_of_one_fund_are_priced_together(self) -> None:
        # TSP's recorded units and its estimated contributions.
        prices = unit_prices(
            [holding("G Fund", 100.0, 1_900.0), holding("G Fund", 10.0, 190.0)]
        )

        self.assertEqual(prices, {"G Fund": 19.0})

    def test_a_part_with_no_value_leaves_the_fund_unpriced(self) -> None:
        prices = unit_prices(
            [holding("G Fund", 100.0, 1_900.0), holding("G Fund", 10.0, None)]
        )

        self.assertEqual(prices, {})

    def test_nothing_is_priced_from_no_units_or_no_value(self) -> None:
        prices = unit_prices(
            [holding("A", 0.0, 10.0), holding("B", 5.0, 0.0), holding(None, 1.0, 1.0)]
        )

        self.assertEqual(prices, {})


if __name__ == "__main__":
    unittest.main()
