# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""The audit reports what only shows when every account is read at once.

Each broker reports its own accounts, and every figure it gives is right. What
none of them can show is the same S&P 500 held as FXAIX at one, VOO at another
and the TSP C Fund at a third -- three unrelated rows to every source, and one
market to the money. The same is true of one ticker spread across a brokerage
and a 529, and of a fee total that silently covers only the funds somebody
looked up.

So the invariants here are about what is *named*:

* one index under two symbols is one overlap, summed across brokers, and one
  symbol on its own is not an overlap however many accounts hold it;
* a fund with no stated ratio is listed as unpriced, never priced at zero, and
  the weighted ratio is over the funds that have one;
* a fund above the threshold is named, and one exactly at it is not;
* a symbol missing from the asset-class table is named rather than left inside
  an "(unclassified)" total;
* a position in another currency or with no value is counted as left out
  rather than added at face value or as nothing;
* two accounts sharing a display name are two accounts, and cash sitting in a
  balance is named beside shares that are explicitly of what is invested;
* a broker that would not open fails the command, because every share printed
  is then wrong -- and a finding alone does not.
"""

import unittest

from config_isolation import UserConfigMixin
from stonksmith.etc.audit import NO_SYMBOL, build_audit, report, run
from stonksmith.etc.config import DEFAULT_FEE_FLAG, get_fee_flag, get_index_tracking
from stonksmith.etc.portfolio import AccountRow, HoldingRow, Portfolio


def held(
    symbol: str | None,
    value: float | None,
    account: str = "Brokerage",
    broker: str = "snaptrade",
    currency: str = "USD",
    key: str | None = None,
) -> HoldingRow:
    """One position, with only what the audit reads filled in."""

    return HoldingRow(
        broker=broker,
        source=broker,
        account=account,
        account_key=key or f"{broker}-{account}",
        symbol=symbol,
        units=1.0,
        value=value,
        currency=currency,
    )


#: An S&P 500 at three brokers under three names, a total-market fund in two
#: accounts, a dear active fund, and a TSP fund nobody priced.
PORTFOLIO = Portfolio(
    holdings=(
        held("FXAIX", 6000.0, account="Roth IRA", broker="fidelity"),
        held("VOO", 3000.0, account="Brokerage"),
        held("C Fund", 1000.0, account="TSP", broker="tsp"),
        held("VTI", 2000.0, account="Brokerage"),
        held("VTI", 500.0, account="529 Plan", broker="schwab529plan"),
        held("AGTHX", 1500.0, account="401k", broker="401k"),
        held("L 2050", 1000.0, account="TSP", broker="tsp"),
    )
)

CLASSES = {
    "FXAIX": "US Stock",
    "VOO": "US Stock",
    "C Fund": "US Stock",
    "VTI": "US Stock",
    "AGTHX": "US Stock",
}
TRACKS = {"FXAIX": "S&P 500", "VOO": "S&P 500", "C Fund": "S&P 500", "VTI": "Total"}
RATIOS = {"FXAIX": 0.015, "VOO": 0.03, "C Fund": 0.05, "VTI": 0.03, "AGTHX": 0.61}


def audit(portfolio: Portfolio = PORTFOLIO, **changes: object):
    """The audit of the portfolio above, with any setting replaced."""

    settings: dict[str, object] = {
        "classes": CLASSES,
        "targets": {"US Stock": 90.0, "Bond": 10.0},
        "tracks": TRACKS,
        "ratios": RATIOS,
        "threshold": 0.25,
        "band": 5.0,
    }
    settings.update(changes)

    return build_audit(portfolio=portfolio, **settings)  # type: ignore[arg-type]


class OneIndexUnderSeveralSymbols(unittest.TestCase):
    def test_three_tickers_at_three_brokers_are_one_overlap(self) -> None:
        found = audit().overlaps

        self.assertEqual([overlap.index for overlap in found], ["S&P 500"])
        self.assertEqual(
            {h.symbol for h in found[0].holdings}, {"FXAIX", "VOO", "C Fund"}
        )
        self.assertAlmostEqual(found[0].value, 10000.0)
        self.assertAlmostEqual(found[0].share, 10000.0 / 15000.0)

    def test_the_fee_is_compared_against_the_cheapest_member(self) -> None:
        overlap = audit().overlaps[0]

        self.assertEqual(overlap.cheapest.symbol if overlap.cheapest else "", "FXAIX")
        # 6000 x 0.015% + 3000 x 0.03% + 1000 x 0.05%, against all 10000 at 0.015%.
        self.assertAlmostEqual(overlap.fee, 0.9 + 0.9 + 0.5)
        self.assertAlmostEqual(overlap.at_cheapest, 1.5)

    def test_one_symbol_in_two_accounts_is_spread_not_overlap(self) -> None:
        result = audit()

        self.assertNotIn("Total", [overlap.index for overlap in result.overlaps])
        self.assertEqual([h.symbol for h in result.spread], ["VTI"])
        self.assertEqual(result.spread[0].accounts, ("Brokerage", "529 Plan"))
        self.assertAlmostEqual(result.spread[0].value, 2500.0)

    def test_nothing_declared_finds_no_overlap_and_says_how_to(self) -> None:
        result = audit(tracks={})

        self.assertEqual(result.overlaps, ())
        self.assertIn("[ALLOCATION] tracks", "\n".join(report(result)))


class AccountsAndCash(unittest.TestCase):
    def test_two_accounts_sharing_a_name_are_two_accounts(self) -> None:
        # Two 529s an alias named alike, one per child.
        portfolio = Portfolio(
            holdings=(
                held("VTI", 100.0, account="529 Plan", key="529-a"),
                held("VTI", 100.0, account="529 Plan", key="529-b"),
            )
        )
        result = audit(portfolio)

        self.assertEqual(result.account_count, 2)
        self.assertEqual([h.symbol for h in result.spread], ["VTI"])
        self.assertIn("across 2 accounts", "\n".join(report(result)))

    def test_cash_in_a_balance_is_named_beside_the_shares(self) -> None:
        portfolio = Portfolio(
            accounts=(
                AccountRow(
                    broker="snaptrade",
                    source="snaptrade",
                    account="Brokerage",
                    account_key="snaptrade-Brokerage",
                    value=100.0,
                ),
            ),
            holdings=(held("VTI", 70.0),),
        )
        lines = "\n".join(report(audit(portfolio)))

        self.assertIn("Plus $30.00 in the accounts and in no position", lines)
        self.assertIn("100.0% of what is invested", lines)
        self.assertNotIn("of the money", lines)


def account(value: float | None, name: str = "Brokerage") -> AccountRow:
    """One account row, keyed as ``held`` keys its positions."""

    return AccountRow(
        broker="snaptrade",
        source="snaptrade",
        account=name,
        account_key=f"snaptrade-{name}",
        value=value,
    )


class TheGapIsOnlyCashWhenEverythingWasValued(unittest.TestCase):
    def test_an_unvalued_account_is_not_reported_as_borrowing(self) -> None:
        portfolio = Portfolio(accounts=(account(None),), holdings=(held("VTI", 100.0),))
        lines = "\n".join(report(audit(portfolio)))

        self.assertNotIn("borrowed", lines)
        self.assertIn("some values are missing", lines)

    def test_an_unvalued_position_is_not_reported_as_cash(self) -> None:
        portfolio = Portfolio(
            accounts=(account(100.0),),
            holdings=(held("VTI", 70.0), held("VXUS", None)),
        )
        lines = "\n".join(report(audit(portfolio)))

        self.assertNotIn("in no position", lines)
        self.assertIn("some values are missing", lines)

    def test_a_complete_negative_gap_is_borrowing(self) -> None:
        portfolio = Portfolio(
            accounts=(account(100.0),), holdings=(held("VTI", 130.0),)
        )

        self.assertIn("Less $30.00 borrowed", "\n".join(report(audit(portfolio))))


class FeesCoverOnlyWhatWasStated(unittest.TestCase):
    def test_an_unpriced_fund_is_listed_and_not_priced_at_zero(self) -> None:
        result = audit()

        self.assertEqual([h.symbol for h in result.unpriced], ["L 2050"])
        self.assertIsNone(result.unpriced[0].annual_fee)
        self.assertAlmostEqual(result.fee_value, 14000.0)
        self.assertIn("L 2050", "\n".join(report(result)))

    def test_the_ratio_is_weighted_by_value(self) -> None:
        result = audit()

        fee = 0.9 + 0.9 + 0.5 + 2500 * 0.0003 + 1500 * 0.0061
        self.assertAlmostEqual(result.fee, fee)
        self.assertAlmostEqual(result.fee_ratio or 0.0, fee / 14000.0 * 100)

    def test_no_ratio_at_all_is_no_figure_rather_than_zero(self) -> None:
        result = audit(ratios={})

        self.assertIsNone(result.fee_ratio)
        self.assertIn("no fund has a stated ratio", "\n".join(report(result)))

    def test_a_fund_above_the_threshold_is_named(self) -> None:
        result = audit()

        self.assertEqual([h.symbol for h in result.flagged], ["AGTHX"])
        self.assertIn("AGTHX", "\n".join(report(result)))

    def test_a_fund_exactly_at_the_threshold_is_not(self) -> None:
        self.assertEqual(audit(threshold=0.61).flagged, ())


class TheMixNamesWhatItCannotPlace(unittest.TestCase):
    def test_an_unclassified_symbol_is_named(self) -> None:
        lines = "\n".join(report(audit()))

        self.assertIn("Not in [ALLOCATION] asset_classes: L 2050", lines)

    def test_a_targeted_class_outside_the_band_is_marked(self) -> None:
        result = audit()
        bond = next(entry for entry in result.mix if entry.label == "Bond")

        self.assertEqual(bond.value, 0.0)
        self.assertAlmostEqual(bond.off or 0.0, -10.0)
        self.assertIn("outside the band", "\n".join(report(result)))

    def test_targets_that_do_not_add_to_a_hundred_are_reported(self) -> None:
        lines = "\n".join(report(audit(targets={"US Stock": 60.0, "Bond": 20.0})))

        self.assertIn("add up to 80%, not 100%", lines)

    def test_unclassified_symbols_are_named_with_no_classes_declared(self) -> None:
        lines = "\n".join(report(audit(classes={})))

        self.assertIn("No asset classes declared", lines)
        self.assertIn("Not in [ALLOCATION] asset_classes: FXAIX", lines)
        # Seven symbols, so two fall below the largest-five list.
        self.assertIn("C Fund", lines.split("Not in [ALLOCATION]")[1])

    def test_a_position_with_no_symbol_is_kept_under_its_own_name(self) -> None:
        portfolio = Portfolio(holdings=(held(None, 100.0),))

        self.assertEqual([h.symbol for h in audit(portfolio).holdings], [NO_SYMBOL])

    def test_positions_with_no_symbol_in_two_accounts_are_not_one_fund(self) -> None:
        portfolio = Portfolio(
            holdings=(
                held(None, 100.0, account="401k", broker="401k"),
                held(None, 200.0, account="529 Plan", broker="schwab529plan"),
                held(None, 50.0, account="401k", broker="401k"),
            )
        )
        result = audit(portfolio)

        self.assertEqual(sorted(h.value for h in result.holdings), [150.0, 200.0])
        self.assertEqual(result.spread, ())


class WhatCannotBeSummedIsCounted(unittest.TestCase):
    def test_another_currency_and_no_value_are_left_out_and_counted(self) -> None:
        portfolio = Portfolio(
            holdings=(
                held("VTI", 1000.0),
                held("XIC", 1000.0, currency="CAD"),
                held("VXUS", None),
            )
        )
        result = audit(portfolio)

        self.assertAlmostEqual(result.invested, 1000.0)
        self.assertEqual(result.skipped, 2)
        self.assertIn("2 positions left out", "\n".join(report(result)))

    def test_an_empty_workspace_says_so_rather_than_printing_zeros(self) -> None:
        self.assertEqual(
            report(audit(Portfolio())),
            ["[-] No positions to audit; run a broker first."],
        )

    def test_balance_only_accounts_are_reported_not_sent_to_rerun(self) -> None:
        portfolio = Portfolio(accounts=(account(1234.56, name="529 Plan"),))
        lines = "\n".join(report(audit(portfolio)))

        self.assertIn("1 account report $1,234.56 with no breakdown", lines)
        self.assertNotIn("run a broker first", lines)

    def test_the_balance_only_figure_is_their_own_subtotal(self) -> None:
        # The second account's only position has no value, so it holds $200 of
        # the total and is not balance-only.
        portfolio = Portfolio(
            accounts=(account(100.0, name="529 Plan"), account(200.0)),
            holdings=(held("VTI", None),),
        )
        lines = "\n".join(report(audit(portfolio)))

        self.assertIn("1 account report $100.00 with no breakdown", lines)

    def test_nothing_left_to_audit_still_says_why(self) -> None:
        portfolio = Portfolio(
            holdings=(held("XIC", 1000.0, currency="CAD"),),
            unreadable=(("tsp", "database is locked"),),
        )
        lines = "\n".join(report(audit(portfolio)))

        self.assertIn("No positions to audit in USD.", lines)
        self.assertIn("1 position left out", lines)
        self.assertIn("tsp (database is locked) could not be read", lines)
        self.assertNotIn("run a broker first", lines)


class TheCommand(UserConfigMixin, unittest.TestCase):
    config_body = (
        "[ALLOCATION]\n"
        "asset_classes =\n    VTI = US Stock\n"
        "targets =\n    US Stock = 1OO\n"
        "tracks =\n    VTI = Total\n    SPYM = Total\n    no separator\n"
        "[FEES]\n"
        "expense_ratios =\n    VTI = O.03\n    SPYM = 0.02\n"
        "flag_above = 0.01\n"
    )

    def test_mistyped_lines_are_reported_not_dropped(self) -> None:
        lines, failed = run(
            portfolio=Portfolio(holdings=(held("VTI", 10.0), held("SPYM", 10.0)))
        )
        text = "\n".join(lines)

        self.assertFalse(failed)
        self.assertIn(
            "Unreadable [FEES] expense_ratios line, skipped: VTI = O.03", text
        )
        self.assertIn("Unreadable [ALLOCATION] targets line, skipped: US Stock", text)
        # Read from the config: both symbols track one index, and SPYM's 0.02%
        # is above the configured 0.01%.
        self.assertIn("Total: $20.00", text)
        self.assertIn("1 fund above 0.01%", text)

    def test_an_unreadable_broker_fails_the_command(self) -> None:
        lines, failed = run(
            portfolio=Portfolio(
                holdings=(held("VTI", 10.0),),
                unreadable=(("tsp", "database is locked"),),
            )
        )

        self.assertTrue(failed)
        self.assertIn("tsp (database is locked) could not be read", "\n".join(lines))

    def test_the_index_table_keeps_case_and_skips_lines_without_a_separator(
        self,
    ) -> None:
        self.assertEqual(get_index_tracking(), {"VTI": "Total", "SPYM": "Total"})

    def test_the_threshold_is_read(self) -> None:
        self.assertEqual(get_fee_flag(), 0.01)


class TheThresholdDefault(UserConfigMixin, unittest.TestCase):
    def test_unset_is_the_default(self) -> None:
        self.assertEqual(get_fee_flag(), DEFAULT_FEE_FLAG)

    def test_unreadable_or_negative_is_the_default(self) -> None:
        for value in ("lots", "-1", "nan"):
            with self.subTest(value=value):
                self.config_body = f"[FEES]\nflag_above = {value}\n"
                self.tearDown()
                self.setUp()

                self.assertEqual(get_fee_flag(), DEFAULT_FEE_FLAG)


if __name__ == "__main__":
    unittest.main()
