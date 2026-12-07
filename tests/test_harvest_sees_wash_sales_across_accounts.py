# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""A loss is only harvestable if no account, taxable or not, buys it back in the window.

Selling at a loss in a brokerage and buying the same fund within 30 days either
side is a wash sale (IRC 1091), and when the purchase lands in an IRA the loss
is not deferred but gone (Rev. Rul. 2008-5). The brokerage that reports the
sale cannot see the Roth reinvesting a dividend, or the monthly deposit into a
manual account, so a harvest that looked only at the taxable account would say
"clear" about exactly the sales that cost the most.

So the invariants here are about what is *seen*:

* a purchase of the same symbol in any account within 30 days is a conflict,
  and one 31 days ago is not; in a tax-advantaged account it says the loss is
  lost for good;
* a dividend reinvested in another account in the last year, and a monthly
  deposit the config schedules, are conflicts too -- purchases nobody places;
* the account's own recent purchase is not a replacement when the sale takes
  every share, and is one when a gain lot stays behind;
* a different fund following the same declared index is a caution, never a
  conflict, because the IRS has not said it is substantially identical;
* lots are rebuilt first-in-first-out only when the movements account for
  every unit held, so a missing transfer cannot date a loss to the wrong year;
  otherwise the position's own cost basis is used and the term is unknown;
* a position with neither is named as unchecked rather than left out;
* nothing is taxable until the config says so, an alias still matches, and a
  line naming no account is reported;
* a broker that would not open fails the command, since its purchases are the
  ones nobody could check.
"""

import datetime as dt
import unittest

from config_isolation import UserConfigMixin
from stonksmith.etc.config import (
    DEFAULT_HARVEST_FLOOR,
    get_harvest_floor,
    get_taxable_accounts,
)
from stonksmith.etc.harvest import (
    LONG,
    SHORT,
    UNKNOWN,
    Harvest,
    Scheduled,
    build_harvest,
    match_taxable,
    rebuild_lots,
    report,
    run,
    term_of,
)
from stonksmith.etc.portfolio import AccountRow, HoldingRow, Portfolio, TransactionRow

TODAY = dt.date(2026, 12, 7)

BROKERAGE = ("snaptrade", "brk-1")
ROTH = ("snaptrade", "roth-1")
TAXABLE = frozenset({BROKERAGE})


def account(key: tuple[str, str], name: str) -> AccountRow:
    """One account, with only what the finder reads."""

    return AccountRow(
        broker=key[0], source="Schwab", account=name, account_key=key[1], value=1.0
    )


def held(
    symbol: str,
    units: float,
    value: float,
    cost: float | None = None,
    key: tuple[str, str] = BROKERAGE,
    name: str = "Brokerage",
) -> HoldingRow:
    """One position."""

    return HoldingRow(
        broker=key[0],
        source="Schwab",
        account=name,
        account_key=key[1],
        symbol=symbol,
        units=units,
        value=value,
        cost_basis=cost,
    )


def moved(
    symbol: str,
    tx_type: str,
    units: float,
    value: float,
    on: dt.date,
    key: tuple[str, str] = BROKERAGE,
    name: str = "Brokerage",
) -> TransactionRow:
    """One movement."""

    return TransactionRow(
        broker=key[0],
        source="Schwab",
        account=name,
        account_key=key[1],
        tx_type=tx_type,
        symbol=symbol,
        units=units,
        value=value,
        traded_on=on.isoformat(),
    )


def days_ago(days: int) -> dt.date:
    """A date relative to TODAY."""

    return TODAY - dt.timedelta(days=days)


ACCOUNTS = (account(BROKERAGE, "Brokerage"), account(ROTH, "Roth IRA"))


def harvest(*rows: HoldingRow | TransactionRow, **kwargs: object) -> Harvest:
    """Build the finder over these rows, the brokerage taxable."""

    return build_harvest(
        portfolio=Portfolio(
            accounts=ACCOUNTS,
            holdings=tuple(row for row in rows if isinstance(row, HoldingRow)),
            transactions=tuple(row for row in rows if isinstance(row, TransactionRow)),
        ),
        taxable=TAXABLE,
        today=TODAY,
        **kwargs,  # type: ignore[arg-type]
    )


#: VXUS bought for $10,000 a year and a half ago, now worth $8,000.
LOSING = (
    held("VXUS", 100.0, 8000.0, cost=10000.0),
    moved("VXUS", "BUY", 100.0, -10000.0, days_ago(540)),
)


class TheWindowIsThirtyDaysInAnyAccount(unittest.TestCase):
    def test_a_clean_loss_is_clear(self) -> None:
        found = harvest(*LOSING)

        self.assertEqual(len(found.candidates), 1)
        self.assertEqual(found.candidates[0].conflicts, ())
        self.assertAlmostEqual(found.candidates[0].loss, -2000.0)
        self.assertEqual(found.clear_on, dt.date(2027, 1, 7))

    def test_an_ira_purchase_inside_the_window_is_a_conflict(self) -> None:
        found = harvest(
            *LOSING,
            moved("VXUS", "BUY", 2.0, -160.0, days_ago(30), key=ROTH, name="Roth IRA"),
        )
        conflicts = found.candidates[0].conflicts

        self.assertEqual([c.account for c in conflicts], ["Roth IRA"])
        self.assertFalse(conflicts[0].taxable)
        lines = "\n".join(report(found))
        self.assertIn("[-] VXUS in Brokerage", lines)
        self.assertIn("lost for good", lines)
        self.assertIn("would be a wash sale", lines)

    def test_a_purchase_thirty_one_days_ago_is_outside(self) -> None:
        found = harvest(
            *LOSING,
            moved("VXUS", "BUY", 2.0, -160.0, days_ago(31), key=ROTH, name="Roth IRA"),
        )

        self.assertEqual(found.candidates[0].conflicts, ())

    def test_a_dividend_reinvested_elsewhere_is_a_conflict(self) -> None:
        found = harvest(
            *LOSING,
            moved("VXUS", "REI", 0.4, -32.0, days_ago(80), key=ROTH, name="Roth IRA"),
        )

        self.assertEqual(
            [c.detail for c in found.candidates[0].conflicts],
            ["reinvests dividends; the next one is a purchase"],
        )

    def test_a_scheduled_deposit_is_a_conflict(self) -> None:
        found = harvest(
            *LOSING,
            scheduled=[
                Scheduled(account="Kid", symbol="VXUS", day=15, source="[MANUAL]")
            ],
        )

        self.assertEqual(
            [c.when for c in found.candidates[0].conflicts], ["day 15 monthly"]
        )

    def test_the_same_index_is_a_caution_not_a_conflict(self) -> None:
        found = harvest(
            *LOSING,
            held("IXUS", 10.0, 700.0, key=ROTH, name="Roth IRA"),
            moved("IXUS", "BUY", 1.0, -70.0, days_ago(3), key=ROTH, name="Roth IRA"),
            tracks={"VXUS": "Intl", "IXUS": "Intl"},
        )
        candidate = found.candidates[0]

        self.assertEqual(candidate.conflicts, ())
        self.assertEqual(len(candidate.cautions), 2)
        self.assertTrue(
            all("substantially identical" in c.detail for c in candidate.cautions)
        )
        self.assertIn("[+] VXUS in Brokerage", "\n".join(report(found)))

    def test_the_same_symbol_held_elsewhere_is_a_caution(self) -> None:
        found = harvest(*LOSING, held("VXUS", 5.0, 400.0, key=ROTH, name="Roth IRA"))

        self.assertEqual(
            [c.account for c in found.candidates[0].cautions], ["Roth IRA"]
        )
        self.assertEqual(found.candidates[0].conflicts, ())


class TheAccountsOwnPurchase(unittest.TestCase):
    def test_is_no_replacement_when_every_share_is_sold(self) -> None:
        # Both lots are at a loss, so the harvest sells them all, the recent
        # one included -- shares sold are not shares that replace them.
        found = harvest(
            held("VXUS", 110.0, 8800.0),
            moved("VXUS", "BUY", 100.0, -10000.0, days_ago(540)),
            moved("VXUS", "BUY", 10.0, -900.0, days_ago(5)),
        )

        self.assertEqual(found.candidates[0].conflicts, ())
        self.assertEqual(len(found.candidates[0].lots), 2)

    def test_is_a_replacement_when_a_gain_lot_stays(self) -> None:
        found = harvest(
            held("VXUS", 110.0, 8800.0),
            moved("VXUS", "BUY", 100.0, -10000.0, days_ago(540)),
            moved("VXUS", "BUY", 10.0, -700.0, days_ago(5)),
        )
        candidate = found.candidates[0]

        self.assertEqual(len(candidate.lots), 1)
        self.assertEqual([c.account for c in candidate.conflicts], ["Brokerage"])
        self.assertTrue(candidate.conflicts[0].taxable)


class LotsAreRebuiltOnlyWhenTheyAddUp(unittest.TestCase):
    def test_fifo_splits_the_terms(self) -> None:
        rows = (
            moved("VTI", "BUY", 10.0, -1000.0, dt.date(2024, 1, 10)),
            moved("VTI", "BUY", 10.0, -1200.0, dt.date(2026, 6, 1)),
            moved("VTI", "SELL", -5.0, 600.0, dt.date(2026, 7, 1)),
        )
        lots = rebuild_lots(held("VTI", 15.0, 1350.0), rows, TODAY)

        assert lots is not None
        self.assertEqual(
            [(lot.units, lot.term) for lot in lots], [(5.0, LONG), (10.0, SHORT)]
        )
        self.assertAlmostEqual(lots[0].cost, 500.0)
        self.assertAlmostEqual(lots[0].gain, 450.0 - 500.0)
        self.assertAlmostEqual(lots[1].gain, 900.0 - 1200.0)

        found = harvest(held("VTI", 15.0, 1350.0), *rows, floor=0.0)
        self.assertEqual(found.candidates[0].by_term, {LONG: -50.0, SHORT: -300.0})

    def test_units_that_do_not_add_up_fall_back_to_the_basis(self) -> None:
        # A transfer in that no movement records: 100 bought, 150 held.
        found = harvest(
            held("VXUS", 150.0, 12000.0, cost=15000.0),
            moved("VXUS", "BUY", 100.0, -10000.0, days_ago(540)),
        )
        candidate = found.candidates[0]

        self.assertEqual(candidate.lots, ())
        self.assertEqual(candidate.by_term, {UNKNOWN: -3000.0})
        self.assertIn("whole position, from its cost basis", "\n".join(report(found)))

    def test_a_sale_of_more_than_was_bought_falls_back(self) -> None:
        rows = (
            moved("VXUS", "BUY", 10.0, -1000.0, days_ago(100)),
            moved("VXUS", "SELL", 20.0, 2000.0, days_ago(50)),
        )

        self.assertIsNone(rebuild_lots(held("VXUS", 10.0, 900.0), rows, TODAY))

    def test_nothing_to_go_on_is_named_unchecked(self) -> None:
        found = harvest(held("VXUS", 100.0, 8000.0))

        self.assertEqual(found.candidates, ())
        self.assertIn(
            "Not checked, VXUS in Brokerage: no cost basis", "\n".join(report(found))
        )

    def test_a_year_to_the_day_is_still_short(self) -> None:
        self.assertEqual(term_of(dt.date(2025, 12, 7), TODAY), SHORT)
        self.assertEqual(term_of(dt.date(2025, 12, 6), TODAY), LONG)
        self.assertEqual(term_of(dt.date(2024, 2, 29), dt.date(2025, 2, 28)), SHORT)
        self.assertEqual(term_of(dt.date(2024, 2, 29), dt.date(2025, 3, 1)), LONG)
        self.assertEqual(term_of(None, TODAY), UNKNOWN)


class OnlyDeclaredAccountsAreTaxable(unittest.TestCase):
    def test_a_loss_in_an_ira_is_not_offered(self) -> None:
        found = harvest(held("VXUS", 100.0, 8000.0, cost=10000.0, key=ROTH))

        self.assertEqual(found.candidates, ())

    def test_a_small_loss_is_counted_below_the_floor(self) -> None:
        found = harvest(held("VXUS", 100.0, 9950.0, cost=10000.0))

        self.assertEqual(found.candidates, ())
        self.assertEqual(found.below_floor, 1)
        self.assertIn("1 more at a loss under $100.00", "\n".join(report(found)))

    def test_none_declared_lists_the_accounts_to_choose_from(self) -> None:
        found = build_harvest(
            portfolio=Portfolio(accounts=ACCOUNTS), taxable=frozenset(), today=TODAY
        )
        lines = report(found)

        self.assertIn("No taxable accounts declared", lines[0])
        self.assertIn("    Schwab / Roth IRA", lines)

    def test_an_alias_still_matches_and_a_typo_is_reported(self) -> None:
        renamed = Portfolio(accounts=(account(BROKERAGE, "Joint"),))

        matched, unmatched = match_taxable(
            portfolio=renamed,
            labels=["Schwab/brokerage", "Schwab / Brokerag"],
            aliases={"Schwab / Brokerage": "Joint"},
        )

        self.assertEqual(matched, TAXABLE)
        self.assertEqual(unmatched, ("Schwab / Brokerag",))


class TheCommand(UserConfigMixin, unittest.TestCase):
    config_body = (
        "[TAX]\ntaxable_accounts =\n    Schwab / Brokerage\nmin_loss = 50\n"
        "[MANUAL]\naccounts =\n    Kid | VXUS | 10 | 2026-01-01\n"
        "contributions =\n    Kid | 100 | 15\n    nonsense\n"
    )

    def test_reads_the_config_and_its_schedules(self) -> None:
        lines, failed = run(
            portfolio=Portfolio(accounts=ACCOUNTS, holdings=(LOSING[0],)),
            today=TODAY,
        )
        text = "\n".join(lines)

        self.assertFalse(failed)
        self.assertEqual(get_taxable_accounts(), ["Schwab / Brokerage"])
        self.assertIn("[-] VXUS in Kid, day 15 monthly", text)
        self.assertIn("Unreadable [MANUAL] contributions line", text)

    def test_an_unreadable_broker_fails_it(self) -> None:
        _, failed = run(
            portfolio=Portfolio(
                accounts=ACCOUNTS, unreadable=(("tsp", "database is locked"),)
            ),
            today=TODAY,
        )

        self.assertTrue(failed)


class TheFloorDefault(UserConfigMixin, unittest.TestCase):
    def test_garbage_answers_the_default(self) -> None:
        for value in ("abc", "-5", "nan", ""):
            with self.subTest(value=value):
                self.config_body = f"[TAX]\nmin_loss = {value}\n"
                self.tearDown()
                self.setUp()

                self.assertEqual(get_harvest_floor(), DEFAULT_HARVEST_FLOOR)


if __name__ == "__main__":
    unittest.main()
