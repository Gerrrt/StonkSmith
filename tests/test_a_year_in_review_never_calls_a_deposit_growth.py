# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""The year in review separates what you put in from what it earned.

A balance that rose by a deposit looks exactly like one that rose by a good
year, so every way a deposit can slip into growth, or growth into deposits, is
pinned here:

* an account with a movement log takes its deposits from the log, whatever the
  source calls them, and a dividend or a purchase inside it is not a deposit;
* an account with no log has them worked out from unit counts, and price moves
  on units already held are growth;
* an account with neither is not split, rather than called all growth;
* movements the aggregator re-sent under new ids count once. SnapTrade did this
  to a live workspace, and a sum over the log doubled two months of deposits;
* a deposit from before an account's first reading is already in that reading;
* the year closes on a reading dated up to 1 January, which is the first one to
  hold money paid in on 31 December;
* a year that began being read in August says so, and is never annualised;
* the index comparison invests the same money on the same days, dividends
  included, and a feed that fails costs that line and nothing else.

Every figure is invented.
"""

import datetime as dt
import json
import unittest
from unittest.mock import MagicMock, patch

import requests

from config_isolation import UserConfigMixin
from stonksmith.etc.cashflow import CashFlow, Month
from stonksmith.etc.config import get_review_benchmark
from stonksmith.etc.portfolio import (
    AccountRow,
    HoldingRow,
    Portfolio,
    TransactionRow,
    net_worth_history,
)
from stonksmith.etc.review import (
    LOG,
    NEITHER,
    UNITS,
    Benchmark,
    Review,
    build_review,
    default_year,
    distinct,
    in_the_index,
    report,
    run,
)
from stonksmith.helpers.quotes import QuotesUnavailable

TODAY = dt.date(2027, 1, 5)


def reading(
    day: str, value: float, key: str = "a", currency: str = "USD"
) -> AccountRow:
    return AccountRow(
        broker="snaptrade",
        source="Bank",
        account=key.upper(),
        account_key=key,
        value=value,
        currency=currency,
        as_of=day,
        scraped_at=f"{day} 21:00:00",
    )


def held(
    day: str,
    units: float | None,
    price: float | None,
    key: str = "a",
    symbol: str = "VTI",
    units_as_of: str | None = None,
    currency: str = "USD",
) -> HoldingRow:
    return HoldingRow(
        broker="snaptrade",
        source="Bank",
        account=key.upper(),
        account_key=key,
        symbol=symbol,
        units=units,
        price=price,
        as_of=day,
        scraped_at=f"{day} 21:00:00",
        units_as_of=units_as_of,
        currency=currency,
    )


def moved(
    day: str,
    tx_type: str,
    value: float | None,
    seen: str = "run-1",
    key: str = "a",
    units: float | None = None,
    price: float | None = None,
    symbol: str | None = None,
    currency: str = "USD",
) -> TransactionRow:
    return TransactionRow(
        broker="snaptrade",
        source="Bank",
        account=key.upper(),
        account_key=key,
        tx_type=tx_type,
        value=value,
        units=units,
        price=price,
        symbol=symbol,
        currency=currency,
        processed_on=day,
        first_seen=seen,
        external_id=f"{seen}-{day}-{tx_type}-{value}",
    )


def review(
    readings: list[AccountRow],
    log: list[TransactionRow] | None = None,
    holdings: list[HoldingRow] | None = None,
    year: int = 2026,
    today: dt.date = TODAY,
    ratios: dict[str, float] | None = None,
    cashflow: CashFlow | None = None,
) -> Review:
    return build_review(
        portfolio=Portfolio(
            net_worth=tuple(net_worth_history(readings)),
            transactions=tuple(log or ()),
            holdings_history=tuple(holdings or ()),
        ),
        year=year,
        today=today,
        ratios=ratios,
        cashflow=cashflow,
    )


YEAR = [reading("2026-01-01", 1000.0), reading("2026-12-31", 1600.0)]


class FromTheLog(unittest.TestCase):
    def test_deposits_come_out_of_growth_whatever_the_source_calls_them(self) -> None:
        for kind in ("CONTRIBUTION", "TRANSFER", "Deposit", "ACH Gift Contribution"):
            with self.subTest(kind=kind):
                (one,) = review(YEAR, [moved("2026-06-01", kind, 500.0)]).accounts

                self.assertEqual(one.method, LOG)
                self.assertEqual(one.added, 500.0)
                self.assertEqual(one.growth, 100.0)

    def test_money_leaving_is_negative_however_it_is_signed(self) -> None:
        for kind, value in (
            ("WITHDRAWAL", 200.0),
            ("WITHDRAWAL", -200.0),
            ("Contribution withdrawal", 200.0),
            ("TRANSFER", -200.0),
            ("Redemption", 200.0),
            ("DISTRIBUTION", -200.0),
        ):
            with self.subTest(kind=kind, value=value):
                (one,) = review(YEAR, [moved("2026-06-01", kind, value)]).accounts

                self.assertEqual(one.added, -200.0)
                self.assertEqual(one.growth, 800.0)

    def test_dividends_and_trades_are_not_deposits(self) -> None:
        found = review(
            YEAR,
            [
                moved("2026-06-01", "DIVIDEND", 40.0),
                moved("2026-06-01", "REI", -40.0),
                moved("2026-06-02", "CAPITAL_GAINS_LONG", 7.0),
                moved("2026-06-03", "INTEREST", -3.0),
                moved("2026-06-04", "BUY", -500.0),
                moved("2026-06-04", "SELL", 500.0),
                # A fund sold back for cash is a sale, not a withdrawal.
                moved("2026-06-05", "REDEMPTION", 500.0, symbol="VTSAX"),
            ],
        )

        self.assertEqual(found.accounts[0].added, 0.0)
        self.assertEqual(found.income.dividends, 40.0)
        self.assertEqual(found.income.capital_gains, 7.0)
        self.assertEqual(found.income.interest, -3.0)
        self.assertEqual(found.income.unknown, ())

    def test_a_reinvestment_named_for_its_dividend_does_not_cancel_it(self) -> None:
        income = review(
            YEAR,
            [
                moved("2026-06-01", "DIVIDEND", 40.0),
                moved("2026-06-01", "Dividend Reinvest", -40.0),
            ],
        ).income

        self.assertEqual(income.dividends, 40.0)

    def test_a_reinvested_payout_is_income_and_not_a_withdrawal(self) -> None:
        found = review(
            YEAR,
            [
                moved("2026-06-01", "Distribution", 70.0),
                moved("2026-06-01", "Distribution Reinvestment", -70.0),
                moved("2026-06-02", "Capital Gain Distribution", 40.0),
                moved("2026-06-02", "Capital Gain Reinvest", -40.0),
            ],
        )

        self.assertEqual(found.accounts[0].added, 0.0)
        self.assertEqual(found.income.dividends, 70.0)
        self.assertEqual(found.income.capital_gains, 40.0)

    def test_money_in_another_currency_is_not_called_growth(self) -> None:
        log = [moved("2026-06-01", "CONTRIBUTION", 500.0, currency="EUR")]

        self.assertEqual(review(YEAR, log).accounts[0].method, NEITHER)
        # A dividend in euros crossed nothing, so the log still stands.
        log = [moved("2026-06-01", "DIVIDEND", 5.0, currency="EUR")]
        self.assertEqual(review(YEAR, log).accounts[0].method, LOG)

    def test_shares_transferred_with_no_dollar_amount_are_priced(self) -> None:
        (one,) = review(
            YEAR, [moved("2026-06-01", "TRANSFER", None, units=5.0, price=60.0)]
        ).accounts

        self.assertEqual(one.added, 300.0)

    def test_a_deposit_before_the_first_reading_is_already_in_it(self) -> None:
        (one,) = review(
            [reading("2026-08-04", 1000.0), reading("2026-12-31", 1100.0)],
            [moved("2026-07-31", "CONTRIBUTION", 500.0)],
        ).accounts

        self.assertEqual((one.added, one.growth), (0.0, 100.0))

    def test_history_re_sent_under_new_ids_counts_once(self) -> None:
        log = [
            moved(day, "TRANSFER", 250.0, seen=seen)
            for seen in ("2026-08-06", "2026-08-14")
            for day in ("2026-06-01", "2026-06-15")
        ]

        # Either order: the log is read back newest first.
        for rows in (log, log[::-1]):
            self.assertEqual(review(YEAR, rows).accounts[0].added, 500.0)

    def test_an_equal_deposit_that_posted_a_run_later_still_counts(self) -> None:
        log = [
            moved("2026-06-01", "TRANSFER", 250.0, seen="2026-06-02"),
            moved("2026-06-01", "TRANSFER", 250.0, seen="2026-06-03"),
        ]

        self.assertEqual(review(YEAR, log).accounts[0].added, 500.0)

    def test_two_equal_deposits_one_run_reported_are_two(self) -> None:
        log = [moved("2026-06-01", "TRANSFER", 250.0) for _ in range(2)]

        self.assertEqual(len(distinct([*log, *log[:1]])), 3)
        self.assertEqual(review(YEAR, log).accounts[0].added, 500.0)

        other = moved("2026-06-15", "TRANSFER", 250.0)
        again = [moved("2026-06-01", "TRANSFER", 250.0, seen="run-2")] * 2
        later = moved("2026-06-15", "TRANSFER", 250.0, seen="run-2")
        self.assertEqual(len(distinct([*log, other, *again, later])), 3)

    def test_a_movement_nothing_knows_is_named_only_where_it_matters(self) -> None:
        readings = [reading("2026-08-04", 1000.0), reading("2026-12-31", 1100.0)]
        inside = review(readings, [moved("2026-09-01", "OTHER", 50.0)])
        before = review(readings, [moved("2026-06-01", "OTHER", 50.0)])

        self.assertEqual(inside.income.unknown, (("OTHER", 50.0),))
        self.assertIn("'OTHER' were not classified", "\n".join(report(inside)[0]))
        self.assertEqual(before.income.unknown, ())

    def test_share_transfers_at_different_prices_are_different(self) -> None:
        log = [
            moved("2026-06-01", "TRANSFER", None, seen="a", units=5.0, price=60.0),
            moved("2026-06-01", "TRANSFER", None, seen="b", units=5.0, price=70.0),
        ]

        self.assertEqual(review(YEAR, log).accounts[0].added, 650.0)

    def test_a_transfer_nobody_valued_is_not_called_growth(self) -> None:
        for value in (None, 0.0):
            with self.subTest(value=value):
                log = [moved("2026-06-01", "TRANSFER", value, units=5.0)]

                self.assertEqual(review(YEAR, log).accounts[0].method, NEITHER)

    def test_a_fee_on_a_contribution_is_a_charge(self) -> None:
        found = review(YEAR, [moved("2026-06-01", "Contribution Fee", -10.0)])

        self.assertEqual(found.accounts[0].added, 0.0)
        self.assertEqual(found.income.charges, -10.0)

    def test_foreign_is_not_a_reinvestment(self) -> None:
        found = review(YEAR, [moved("2026-06-01", "FOREIGN ADJUSTMENT", 5.0)])

        self.assertEqual(found.income.unknown, (("FOREIGN ADJUSTMENT", 5.0),))

    def test_a_log_that_began_late_gives_way_to_the_units(self) -> None:
        readings = [*YEAR[:1], reading("2026-06-01", 1600.0), YEAR[1]]
        log = [moved("2026-10-01", "DIVIDEND", 1.0)]
        units = [
            held("2026-01-01", 10, 100.0),
            held("2026-06-01", 16, 100.0),
            held("2026-12-31", 16, 100.0),
        ]
        (one,) = review(readings, log, units).accounts
        unproven = review(readings, log)

        self.assertEqual((one.method, one.added), (UNITS, 600.0))
        self.assertIn(
            "its movement log begins 2026-10-01", "\n".join(report(unproven)[0])
        )

    def test_a_deposit_held_before_it_settled_does_not_discredit_the_log(self) -> None:
        readings = [*YEAR[:1], reading("2026-12-25", 1600.0), YEAR[1]]
        (one,) = review(
            readings,
            [moved("2026-12-28", "CONTRIBUTION", 600.0)],
            [
                held("2026-01-01", 10, 100.0),
                held("2026-12-25", 16, 100.0),
                held("2026-12-31", 16, 100.0),
            ],
        ).accounts

        self.assertEqual((one.method, one.added), (LOG, 600.0))

    def test_a_log_that_stopped_gives_way_to_the_units(self) -> None:
        readings = [*YEAR[:1], reading("2026-06-01", 1000.0), YEAR[1]]
        # The second came after the year, and must not vouch for it.
        log = [
            moved("2026-02-01", "DIVIDEND", 1.0),
            moved("2027-01-04", "DIVIDEND", 1.0),
        ]

        for units, method, added in ((16, UNITS, 600.0), (10, LOG, 0.0)):
            with self.subTest(units=units):
                (one,) = review(
                    readings,
                    log,
                    [
                        held("2026-01-01", 10, 100.0),
                        held("2026-06-01", 10, 100.0),
                        held("2026-12-31", units, 1600.0 / units),
                    ],
                ).accounts

                self.assertEqual((one.method, one.added), (method, added))

    def test_a_deposit_and_a_withdrawal_it_missed_do_not_cancel(self) -> None:
        readings = [
            YEAR[0],
            reading("2026-02-01", 2000.0),
            reading("2026-12-01", 1000.0),
            reading("2026-12-31", 1000.0),
        ]
        (one,) = review(
            readings,
            [moved("2026-06-01", "DIVIDEND", 1.0)],
            [
                held("2026-01-01", 10, 100.0),
                held("2026-02-01", 20, 100.0),
                held("2026-12-01", 10, 100.0),
                held("2026-12-31", 10, 100.0),
            ],
        ).accounts

        self.assertEqual(one.method, UNITS)
        self.assertEqual([f.amount for f in one.flows], [1000.0, -1000.0])

    def test_price_noise_that_comes_back_does_not_discredit_the_log(self) -> None:
        days = [f"2026-02-{day:02}" for day in range(1, 11)]
        values = [1000.0 + 20.0 * (n % 2) for n in range(10)]
        (one,) = review(
            [YEAR[0], *map(reading, days, values, strict=True), YEAR[1]],
            [moved("2026-06-01", "CONTRIBUTION", 600.0)],
            [
                held("2026-01-01", 10, 100.0),
                *(held(day, 10, 100.0) for day in days),
            ],
        ).accounts

        self.assertEqual((one.method, one.added), (LOG, 600.0))


class FromTheUnits(unittest.TestCase):
    def test_an_end_with_no_units_leaves_the_account_unsplit(self) -> None:
        priced = [held("2026-01-01", 10, 100.0), held("2026-06-01", 10, 100.0)]
        (one,) = review(
            [*YEAR[:1], reading("2026-06-01", 1000.0), YEAR[1]], holdings=priced
        ).accounts

        self.assertEqual(one.method, NEITHER)

    def test_a_holding_with_no_count_leaves_the_account_unsplit(self) -> None:
        (one,) = review(
            YEAR,
            holdings=[
                *(held(day, 10, 50.0) for day in ("2026-01-01", "2026-12-31")),
                held("2026-12-31", None, None, symbol="PRIVATE"),
            ],
        ).accounts

        self.assertEqual(one.method, NEITHER)

    def test_price_on_units_held_is_growth_and_the_rest_was_added(self) -> None:
        (one,) = review(
            [reading("2026-01-01", 1000.0), reading("2026-06-01", 1650.0)],
            holdings=[held("2026-01-01", 10, 100.0), held("2026-06-01", 15, 110.0)],
        ).accounts

        self.assertEqual(one.method, UNITS)
        self.assertEqual((one.added, one.growth), (550.0, 100.0))

    def test_two_rows_of_one_symbol_are_one_position(self) -> None:
        (one,) = review(
            [reading("2026-01-01", 1000.0), reading("2026-06-01", 1320.0)],
            holdings=[
                held("2026-01-01", 10, 100.0),
                held("2026-06-01", 10, 110.0),
                held("2026-06-01", 2, 110.0),
            ],
        ).accounts

        self.assertEqual((one.added, one.growth), (220.0, 100.0))

    def test_a_stock_split_is_neither(self) -> None:
        flat = [reading("2026-01-01", 1000.0), reading("2026-12-31", 1000.0)]

        for units, price, method, added in (
            (20.0, 50.0, UNITS, 0.0),
            (1.0, 1000.0, UNITS, 0.0),
            (15.0, 1000.0 / 15, UNITS, 0.0),
            # Units that do not divide evenly: a split and a purchase, or a crash.
            (18.5, 1000.0 / 18.5, NEITHER, 0.0),
            # Half as many again in a fall of a tenth is a purchase.
            (15.0, 90.0, UNITS, 100.0),
        ):
            with self.subTest(units=units, price=price):
                (one,) = review(
                    flat,
                    holdings=[
                        held("2026-01-01", 10, 100.0),
                        held("2026-12-31", units, price),
                    ],
                ).accounts

                self.assertEqual(one.method, method)
                self.assertAlmostEqual(one.added, added)

    def test_a_price_in_another_currency_leaves_the_account_unsplit(self) -> None:
        (one,) = review(
            YEAR,
            holdings=[
                held("2026-01-01", 10, 100.0, currency="EUR"),
                held("2026-12-31", 10, 110.0, currency="EUR"),
            ],
        ).accounts

        self.assertEqual(one.method, NEITHER)

    def test_a_reading_of_no_units_holds_nothing(self) -> None:
        found = review(
            [
                reading("2026-01-01", 1000.0),
                reading("2026-07-02", 1000.0),
                reading("2026-12-31", 1000.0),
            ],
            holdings=[
                held("2026-01-01", 10, 100.0),
                held("2026-07-02", 0.0, 100.0),
                held("2026-12-31", 0.0, 100.0),
            ],
            ratios={"VTI": 1.0},
        )

        self.assertEqual(
            (found.accounts[0].method, found.accounts[0].added), (UNITS, 0)
        )
        # Half a year of 1% on 1000, and nothing once it was sold.
        self.assertAlmostEqual(found.fees.amount, 1000 * 0.01 * 182 / 365)

    def test_a_sale_to_cash_is_neither(self) -> None:
        (one,) = review(
            [reading("2026-01-01", 1000.0), reading("2026-06-01", 1000.0)],
            holdings=[
                held("2026-01-01", 10, 100.0),
                held("2026-06-01", 1, 1.0, symbol="CASH"),
            ],
        ).accounts

        self.assertEqual((one.added, one.growth), (0.0, 0.0))

    def test_an_unpriced_position_leaves_the_account_unsplit(self) -> None:
        found = review(
            YEAR,
            holdings=[held("2026-01-01", 10, None), held("2026-12-31", 10, None)],
        )
        text = "\n".join(report(found)[0])

        self.assertEqual(found.accounts[0].method, NEITHER)
        self.assertEqual(found.growth, 0.0)
        self.assertIn("no unit counts that settle it", text)
        self.assertNotIn("Investment growth", text)

    def test_an_old_unit_count_says_deposits_are_missing(self) -> None:
        for counted, warned in (("2026-08-07", True), ("2026-12-15", False)):
            with self.subTest(counted=counted):
                found = review(
                    YEAR,
                    holdings=[
                        held("2026-01-01", 10, 100.0),
                        held("2026-12-31", 10, 160.0, units_as_of=counted),
                    ],
                )
                text = "\n".join(report(found)[0])

                self.assertEqual("its unit count is from" in text, warned)


class TheEdgesOfTheYear(unittest.TestCase):
    def test_a_new_years_day_reading_closes_one_year_and_opens_the_next(self) -> None:
        readings = [
            reading("2026-01-01", 1000.0),
            reading("2026-12-31", 1100.0),
            reading("2027-01-01", 1600.0),
            reading("2027-01-04", 1700.0),
        ]
        log = [moved("2026-12-31", "CONTRIBUTION", 500.0)]

        (old,) = review(readings, log).accounts
        (new,) = review(readings, log, year=2027).accounts

        self.assertEqual((old.closing, old.added, old.growth), (1600.0, 500.0, 100.0))
        self.assertEqual((new.opening, new.closing, new.added), (1600.0, 1700.0, 0.0))

    def test_only_a_reading_inside_the_year_counts(self) -> None:
        new_year = [reading("2026-01-01", 1000.0)]

        self.assertEqual(len(review(new_year).accounts), 1)
        self.assertEqual(review(new_year, year=2025).accounts, ())

    def test_a_reading_too_old_to_carry_does_not_open_the_year(self) -> None:
        (one,) = review(
            [
                reading("2025-06-01", 10.0),
                reading("2026-02-01", 1000.0),
                reading("2026-12-31", 1100.0),
            ]
        ).accounts

        self.assertEqual(one.opened, dt.date(2026, 2, 1))

    def test_a_short_year_says_so_and_a_whole_one_does_not(self) -> None:
        late = [reading("2026-08-04", 1000.0), reading("2026-12-31", 1100.0)]

        self.assertIn("not the whole year", "\n".join(report(review(late))[0]))
        self.assertNotIn("not the whole year", "\n".join(report(review(YEAR))[0]))

    def test_a_year_with_no_reading_fails(self) -> None:
        lines, failed = report(review(YEAR, year=2024))

        self.assertTrue(failed)
        self.assertIn("No account was read during 2024", lines[-1])

    def test_january_reviews_the_year_that_ended(self) -> None:
        self.assertEqual(default_year(dt.date(2027, 1, 31)), 2026)
        self.assertEqual(default_year(dt.date(2027, 2, 1)), 2027)

    def test_another_currency_is_named_and_not_added(self) -> None:
        found = review(
            [
                *YEAR,
                reading("2026-01-01", 9.0, key="eur", currency="EUR"),
                reading("2026-12-31", 9.0, key="eur", currency="EUR"),
            ]
        )

        self.assertEqual(len(found.accounts), 1)
        self.assertIn("EUR is not in USD", report(found)[0][0])

    def test_a_broker_that_would_not_open_fails_the_run(self) -> None:
        lines, failed = report(
            build_review(
                portfolio=Portfolio(
                    net_worth=tuple(net_worth_history(YEAR)),
                    unreadable=(("tsp", "corrupt"),),
                ),
                year=2026,
                today=TODAY,
            )
        )

        self.assertTrue(failed)
        self.assertIn("Could not read tsp", lines[0])


class TheRate(unittest.TestCase):
    def test_a_late_deposit_does_not_dilute_the_return(self) -> None:
        readings = [reading("2026-01-01", 1000.0), reading("2026-12-31", 2100.0)]
        found = review(readings, [moved("2026-12-31", "CONTRIBUTION", 1000.0)])

        self.assertAlmostEqual(found.rate or 0.0, 0.10)

    def test_shares_are_printed_only_when_both_helped(self) -> None:
        up = review(YEAR, [moved("2026-06-01", "CONTRIBUTION", 450.0)])
        down = review(YEAR, [moved("2026-06-01", "CONTRIBUTION", 900.0)])

        self.assertIn(
            "Of the $600 increase, 75% was money you added and 25% was growth.",
            "\n".join(report(up)[0]),
        )
        self.assertNotIn("increase", "\n".join(report(down)[0]))


FUND = Benchmark(
    symbol="VTI",
    prices={
        dt.date(2025, 12, 31): 100.0,
        dt.date(2026, 6, 1): 110.0,
        dt.date(2026, 12, 31): 121.0,
    },
    dividends={dt.date(2026, 6, 1): 11.0},
)


class TheIndex(UserConfigMixin, unittest.TestCase):
    config_body = "[REVIEW]\nbenchmark = vti\n"

    def test_the_same_money_goes_in_on_the_same_days(self) -> None:
        # Both readings on a holiday, so each can only hold the close before.
        found = review(
            [reading("2026-01-01", 1000.0), reading("2027-01-01", 1600.0)],
            [moved("2026-06-01", "CONTRIBUTION", 500.0)],
        )

        # 1000 from the start: 1.21 x 1.1 for the dividend. 500 from 1 June,
        # bought on the ex-date and so not paid it: 1.1.
        for gain in in_the_index(found, FUND) or (0.0, 0.0):
            self.assertAlmostEqual(gain, 331.0 + 50.0)

        self.assertIn(
            "would have grown $381: you were $281 behind.",
            "\n".join(report(found, FUND)[0]),
        )

    def test_a_reading_that_may_hold_yesterdays_close_gives_a_range(self) -> None:
        """Live prices moved one real opening by 2% in a day: no one figure."""

        fund = Benchmark(
            symbol="VTI",
            prices={
                dt.date(2026, 8, 3): 100.0,
                dt.date(2026, 8, 4): 110.0,
                dt.date(2026, 12, 31): 99.0,
            },
            dividends={},
        )
        found = review(
            [reading("2026-08-04", 1000.0), reading("2027-01-01", 1450.0)],
            [moved("2026-12-31", "CONTRIBUTION", 500.0)],
        )
        text = "\n".join(report(found, fund)[0])

        self.assertIn(
            "between -$100 and -$10: you were between $40 behind and $50 ahead.", text
        )
        self.assertIn("A range, because", text)

    def test_money_added_on_the_last_day_has_grown_nothing(self) -> None:
        fund = Benchmark(
            symbol="VTI",
            prices={dt.date(2026, 1, 1): 10.0, dt.date(2026, 12, 30): 10.0}
            | {dt.date(2026, 12, 31): 20.0, dt.date(2025, 12, 31): 10.0},
            dividends={},
        )
        found = review(YEAR, [moved("2026-12-31", "CONTRIBUTION", 500.0)])

        # Only the opening 1000 doubled, or had not yet.
        self.assertEqual(in_the_index(found, fund), (0.0, 1000.0))

    def test_each_end_can_hold_either_close(self) -> None:
        """Moving both ends together once gave $100 either way, falsely exact."""

        fund = Benchmark(
            symbol="VTI",
            prices={
                dt.date(2026, 1, 4): 100.0,
                dt.date(2026, 1, 5): 110.0,
                dt.date(2026, 12, 30): 110.0,
                dt.date(2026, 12, 31): 121.0,
            },
            dividends={},
        )
        found = review(
            [reading("2026-01-05", 1000.0), reading("2026-12-31", 1000.0)],
            [moved("2026-06-01", "DIVIDEND", 1.0)],
        )
        low, high = in_the_index(found, fund) or (1.0, 1.0)

        self.assertAlmostEqual(low, 0.0)
        self.assertAlmostEqual(high, 210.0)

    def test_a_fund_younger_than_the_money_is_not_compared(self) -> None:
        young = Benchmark("NEW", {dt.date(2026, 6, 1): 1.0}, {})
        found = review(YEAR, [moved("2026-06-01", "CONTRIBUTION", 1.0)])

        self.assertIn("has no price within", "\n".join(report(found, young)[0]))

    def test_a_fund_that_stopped_trading_is_not_valued_at_its_last_price(self) -> None:
        stopped = Benchmark(
            "OLD",
            {d: p for d, p in FUND.prices.items() if d.month != 12 or d.year < 2026},
            {},
        )
        found = review(YEAR, [moved("2026-06-01", "CONTRIBUTION", 1.0)])

        self.assertIn("has no price within", "\n".join(report(found, stopped)[0]))

    def test_an_account_read_once_has_no_time_to_compare(self) -> None:
        fund = Benchmark(
            "VTI", {dt.date(2026, 8, 3): 100.0, dt.date(2026, 8, 4): 110.0}, {}
        )
        found = review(
            [reading("2026-08-04", 1000.0)], [moved("2026-08-01", "DIVIDEND", 1.0)]
        )

        self.assertEqual(found.accounts[0].method, LOG)
        self.assertEqual(in_the_index(found, fund), (0.0, 0.0))
        self.assertNotIn("VTI", "\n".join(report(found, fund)[0]))

    def run_with(self, get: MagicMock) -> tuple[str, bool]:
        with patch("requests.get", get):
            lines, failed = run(
                portfolio=Portfolio(
                    net_worth=tuple(net_worth_history(YEAR)),
                    transactions=(moved("2026-06-01", "CONTRIBUTION", 500.0),),
                ),
                year=2026,
                today=TODAY,
                cashflow=None,
            )

        return "\n".join(lines), failed

    def test_the_request_names_the_fund_and_the_days_and_nothing_else(self) -> None:
        stamps = [
            int(dt.datetime(y, m, d, 15, tzinfo=dt.UTC).timestamp())
            for y, m, d in ((2025, 12, 31), (2026, 6, 1), (2026, 12, 30))
        ]
        payload = {
            "chart": {
                "result": [
                    {
                        "meta": {"gmtoffset": 0},
                        "timestamp": stamps,
                        "indicators": {"quote": [{"close": [100.0, 105.0, 110.0]}]},
                    }
                ]
            }
        }
        get = MagicMock(return_value=MagicMock(text=json.dumps(payload)))

        text, failed = self.run_with(get)

        self.assertFalse(failed)
        self.assertIn("in VTI, dividends reinvested, would have grown", text)
        url = get.call_args.args[0]
        self.assertRegex(
            url, r"/chart/VTI\?interval=1d&period1=\d+&period2=\d+&events=div$"
        )

    def test_a_feed_that_fails_costs_only_the_comparison(self) -> None:
        text, failed = self.run_with(
            MagicMock(side_effect=requests.ConnectionError("https://secret"))
        )

        self.assertFalse(failed)
        self.assertIn("No index comparison: VTI: ", text)
        self.assertNotIn("secret", text)
        self.assertIn("Investment growth", text)


class TheSetting(UserConfigMixin, unittest.TestCase):
    config_body = "[REVIEW]\nbenchmark = VTI/../x?y\n"

    def test_a_benchmark_that_is_not_a_ticker_is_refused(self) -> None:
        symbol, problem = get_review_benchmark()

        self.assertEqual(symbol, "")
        self.assertIn("not a ticker", problem)


class Switched(UserConfigMixin, unittest.TestCase):
    config_body = "[REVIEW]\nbenchmark =\n"

    def test_blank_makes_no_request_and_prints_no_line(self) -> None:
        get = MagicMock(side_effect=QuotesUnavailable("asked"))

        with patch("requests.get", get):
            lines, _ = run(
                portfolio=Portfolio(
                    net_worth=tuple(net_worth_history(YEAR)),
                    transactions=(moved("2026-06-01", "CONTRIBUTION", 1.0),),
                ),
                year=2026,
                today=TODAY,
                cashflow=None,
            )

        get.assert_not_called()
        self.assertNotIn("index comparison", "\n".join(lines))


class FeesAndSaving(UserConfigMixin, unittest.TestCase):
    def test_fees_are_charged_for_the_days_held_and_gaps_are_named(self) -> None:
        found = review(
            YEAR,
            holdings=[
                held("2026-01-01", 10, 100.0),
                held("2026-01-01", 1, 50.0, symbol="ODD"),
                held("2026-12-31", 10, 160.0),
            ],
            ratios={"VTI": 1.0},
        )

        self.assertAlmostEqual(found.fees.amount, 1000 * 0.01 * 364 / 365)
        self.assertEqual(found.fees.unpriced, ("ODD",))

    def test_saving_is_the_years_full_months_only(self) -> None:
        months = (
            Month("2025-12-01", 1000.0, 1000.0, complete=True),
            Month("2026-11-01", 1000.0, 750.0, complete=True),
            Month("2026-12-01", 1000.0, 0.0, complete=False),
        )
        found = review(YEAR, cashflow=CashFlow(months=months))

        self.assertIn(
            "Saved $250 of $1,000 income (25% of income) over 1 full month(s)",
            "\n".join(report(found)[0]),
        )

    def test_a_misspelt_savings_group_is_named(self) -> None:
        cashflow = CashFlow(
            months=(Month("2026-11-01", 1000.0, 750.0, complete=True),),
            unmatched=("Investmnts",),
        )

        with patch("requests.get", side_effect=requests.ConnectionError):
            lines, _ = run(
                portfolio=Portfolio(net_worth=tuple(net_worth_history(YEAR))),
                year=2026,
                today=TODAY,
                cashflow=cashflow,
            )

        self.assertIn("savings_groups names 'Investmnts'", "\n".join(lines))


if __name__ == "__main__":
    unittest.main()
