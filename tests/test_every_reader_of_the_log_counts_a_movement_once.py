# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""Everything that reads the movement log sees each movement once, signed right.

SnapTrade did two things to a live workspace that no reader could see from one
row. It sent two months of history again under new ids, and the Transactions
tab, the brief's income and the exports all counted it twice. And it sent
Schwab's margin interest as positive in some months and negative in others, so
charges cancelled each other out.

Both are put right where the log is read, so they are pinned there:

* a re-sent history is listed once, in the order the reader gave it;
* two equal deposits that are really two stay two;
* Schwab's margin interest is a charge whatever its sign, and interest Schwab
  paid, or anyone else did, is still income;
* an export with no signs in it does not call a charge income.

Every figure is invented.
"""

import unittest
from typing import Any
from unittest.mock import MagicMock

from stonksmith.etc.portfolio import TransactionRow, read_broker
from stonksmith.etc.wealthfolio import activity_rows

#: One run that saw some history, and a later one that was sent it again.
FIRST = "2026-08-06 21:00:00"
AGAIN = "2026-08-14 21:00:00"

CHARGED = "INTEREST 05/28THRU 06/28"


def stored(
    day: str,
    tx_type: str = "TRANSFER",
    value: float | None = 250.0,
    seen: str = FIRST,
    description: str | None = None,
    nth: int = 0,
    key: str = "key",
) -> tuple[Any, ...]:
    """One row in get_current_transactions() order."""

    return (
        key,
        tx_type,
        None,
        description,
        None,
        None,
        value,
        "USD",
        day,
        day,
        seen,
        f"{seen}-{day}-{tx_type}-{nth}",
    )


def read(*rows: tuple[Any, ...], source: str = "Schwab") -> list[TransactionRow]:
    """What every consumer of the log is given for these stored rows."""

    db = MagicMock()
    db.get_current_accounts.return_value = [
        (key, where, "Brokerage", None, None, 1.0, "USD", "2026-08-14", AGAIN)
        for key, where in (("key", source), ("other", "Fidelity"))
    ]
    db.get_current_holdings.return_value = []
    db.get_current_transactions.return_value = list(rows)

    return read_broker(broker="snaptrade", db=db)[2]


class ReSentHistory(unittest.TestCase):
    def test_it_is_listed_once_whichever_order_it_is_read_in(self) -> None:
        log = [
            stored(day, seen=seen)
            for seen in (FIRST, AGAIN)
            for day in ("2026-06-01", "2026-06-15")
        ]

        for rows in (log, log[::-1]):
            found = read(*rows)

            self.assertEqual(
                [row.processed_on for row in found], ["2026-06-15", "2026-06-01"]
            )
            # The first sighting stays, so the brief does not call it new.
            self.assertEqual({row.first_seen for row in found}, {FIRST})

    def test_movements_on_one_day_keep_the_readers_order(self) -> None:
        rows = [
            stored("2026-06-01", value=value, seen=seen)
            for value, seen in ((2.0, AGAIN), (1.0, FIRST))
        ]

        self.assertEqual([row.value for row in read(*rows)], [2.0, 1.0])

    def test_an_equal_deposit_that_posted_a_run_later_still_counts(self) -> None:
        log = [
            stored("2026-06-01", seen="2026-06-02 21:00:00"),
            stored("2026-06-01", seen="2026-06-03 21:00:00"),
        ]

        self.assertEqual(len(read(*log)), 2)

    def test_late_deposits_in_two_runs_of_one_day_still_count(self) -> None:
        # Neither run repeats two days, so neither is a history sent again.
        log = [
            stored("2026-06-01"),
            stored("2026-06-15"),
            stored("2026-06-01", seen="2026-08-14 09:00:00"),
            stored("2026-06-15", seen="2026-08-14 21:00:00"),
        ]

        self.assertEqual(len(read(*log)), 4)

    def test_one_brokerages_re_send_says_nothing_about_another(self) -> None:
        # Every account in a run shares its timestamp, whichever brokerage.
        again = [
            stored(day, seen=seen, key="other")
            for seen in (FIRST, AGAIN)
            for day in ("2026-06-01", "2026-06-15")
        ]
        late = [stored("2026-06-01", seen=seen) for seen in (FIRST, AGAIN)]
        found = read(*again, *late)

        self.assertEqual(sum(row.account_key == "key" for row in found), 2)
        self.assertEqual(sum(row.account_key == "other" for row in found), 2)

    def test_a_missing_date_is_not_a_second_day(self) -> None:
        log = [
            stored(day, seen=seen)
            for seen in (FIRST, AGAIN)
            for day in ("2026-06-01", "")
        ]

        self.assertEqual(len(read(*log)), 4)

    def test_two_equal_deposits_one_run_reported_are_two(self) -> None:
        twins = [stored("2026-06-01", nth=nth) for nth in range(2)]
        self.assertEqual(len(read(*twins)), 2)

        other = stored("2026-06-15")
        again = [stored("2026-06-01", seen=AGAIN, nth=nth) for nth in range(2)]
        later = stored("2026-06-15", seen=AGAIN)
        self.assertEqual(len(read(*twins, other, *again, later)), 3)

    def test_one_sent_again_with_its_sign_put_right_is_still_once(self) -> None:
        found = read(
            stored("2026-06-15"),
            stored("2026-06-29", "INTEREST", 3.0, description=CHARGED),
            stored("2026-06-15", seen=AGAIN),
            stored("2026-06-29", "INTEREST", -3.0, seen=AGAIN, description=CHARGED),
        )

        self.assertEqual([row.value for row in found], [-3.0, 250.0])


class Interest(unittest.TestCase):
    def test_margin_interest_at_schwab_is_a_charge_however_it_is_signed(self) -> None:
        for value in (3.0, -3.0):
            for words in (CHARGED, "INTEREST 05/28THRU06/28"):
                with self.subTest(value=value, words=words):
                    (row,) = read(
                        stored("2026-06-29", "INTEREST", value, description=words)
                    )

                    self.assertEqual(row.value, -3.0)

    def test_interest_received_is_still_income(self) -> None:
        for source, words in (
            ("Schwab", "BANK INT 051626-061526 SCHWAB BANK"),
            ("Schwab", "SCHWAB1 INT 05/28-06/28"),
            ("Schwab", None),
            ("Fidelity", "INTEREST EARNED CASH"),
            ("Elsewhere", CHARGED),
        ):
            with self.subTest(source=source, words=words):
                (row,) = read(
                    stored("2026-06-29", "INTEREST", 3.0, description=words),
                    source=source,
                )

                self.assertEqual(row.value, 3.0)

    def test_an_amount_nobody_gave_stays_empty(self) -> None:
        (row,) = read(stored("2026-06-29", "INTEREST", None, description=CHARGED))

        self.assertIsNone(row.value)

    def test_an_export_without_signs_calls_a_charge_a_fee(self) -> None:
        for words, kind in ((CHARGED, "FEE"), ("BANK INT", "INTEREST")):
            with self.subTest(words=words):
                (row,) = read(stored("2026-06-29", "INTEREST", 3.0, description=words))
                (written,), reason = activity_rows(row)

                self.assertIsNone(reason)
                self.assertEqual((written[3], written[-1]), (kind, "3"))


if __name__ == "__main__":
    unittest.main()
