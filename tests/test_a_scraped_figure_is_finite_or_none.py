# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""A figure read off a page or statement is a finite number, or None.

``to_amount()`` and ``tsp.to_number()`` both promise None rather than a guess,
and both handed back ``inf`` for a long enough run of digits: ``float()`` does
not raise on overflow from a string, it saturates. ``inf`` then sails through
every ``is None`` check downstream and turns a total into ``inf``.

``to_amount()`` also guessed. It strips everything that is not a digit or a
separator, so ``"1e400"`` lost its ``e`` and became 1400.0 -- a plausible number
built out of a value that said something else entirely. Scientific notation is
not a format any broker here emits, so it is refused like a unit is.

``statement_period()`` promised None for a statement without a period, and
raised ValueError out of ``strptime`` for one whose period is not a real date
("00-01-2024", "02-30-2026"). Its caller reads the period before anything else,
so one bad PDF ended the TSP module rather than being reported.

All three were found by the parser fuzzer in docs/pentest-report.md (SS-05).
"""

import unittest
from decimal import Decimal

from stonksmith.helpers import tsp
from stonksmith.helpers.normalize import to_amount


class FiniteTests(unittest.TestCase):
    """Overflow is not a number."""

    def test_to_amount_refuses_an_overflowing_string(self) -> None:
        self.assertIsNone(to_amount("9" * 400))
        self.assertIsNone(to_amount("$" + "9" * 400 + ".00"))

    def test_to_amount_refuses_a_non_finite_float(self) -> None:
        self.assertIsNone(to_amount(float("nan")))
        self.assertIsNone(to_amount(float("inf")))
        self.assertIsNone(to_amount(Decimal("Infinity")))
        self.assertIsNone(to_amount(10**400))

    def test_tsp_to_number_refuses_an_overflowing_string(self) -> None:
        self.assertIsNone(tsp.to_number("9" * 400))

    def test_ordinary_figures_still_read(self) -> None:
        self.assertEqual(to_amount("$1,234.56"), 1234.56)
        self.assertEqual(to_amount("(12.50)"), -12.5)
        self.assertEqual(tsp.to_number("$-25.00"), -25.0)


class NoGuessTests(unittest.TestCase):
    """Scientific notation is refused, not reassembled."""

    def test_an_exponent_is_not_read_as_digits(self) -> None:
        for text in ("1e400", "$1e999", "1.5E+03", "2e-5", "1.e400", "1,e5"):
            with self.subTest(text=text):
                self.assertIsNone(to_amount(text))

    def test_a_word_with_an_e_in_it_is_unaffected(self) -> None:
        # Only digit-e-digit is an exponent. "Fee 12.00" is still 12.
        self.assertEqual(to_amount("Fee 12.00"), 12.0)


class StatementPeriodTests(unittest.TestCase):
    """An impossible date is no period, not a traceback."""

    def test_impossible_dates(self) -> None:
        for text in (
            "00-01-2024 to 12-31-2024",
            "02-30-2026 to 03-31-2026",
            "01-01-2026 to 13-01-2026",
        ):
            with self.subTest(text=text):
                self.assertIsNone(tsp.statement_period(text=text))

    def test_a_real_period_still_reads(self) -> None:
        found = tsp.statement_period(text="01-01-2026 to 03-31-2026")
        self.assertIsNotNone(found)


if __name__ == "__main__":
    unittest.main()
