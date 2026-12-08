# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""A TSP price file the csv reader cannot follow parses to nothing, not a crash.

``fund_prices()`` reads whatever tsp.gov -- or a block page, or a proxy, or a
``--prices`` file -- answers with, and the broker handles an empty result with
its own report: "parsed to no rows at all ... probably an error page". A
``csv.Error`` skipped that and ended the run with a traceback.

Coverage-guided fuzzing found the first one in under 1,500 inputs
(docs/fuzzing-and-sast.md, FZ-06): a carriage return outside quotes, which the
reader refused because the text was not opened with ``newline=""`` as the csv
module documents. The second is a field past csv's size limit, which no
``newline`` setting helps.

Reverting the fix fails both tests with ``_csv.Error``.
"""

import csv
import datetime as dt
import unittest

from stonksmith.helpers.tsp import fund_prices

HEADER = "Date,G Fund,L 2050"


class PriceFileTests(unittest.TestCase):
    def test_a_lone_carriage_return_is_a_line_break(self) -> None:
        text: str = f'{HEADER}\n2026-01-02,"18.5",12.0\r2026-01-05,18.6,12.1\n'

        self.assertEqual(
            sorted(str(day) for day in fund_prices(text=text)),
            ["2026-01-02", "2026-01-05"],
        )

    def test_a_field_past_the_size_limit_is_no_prices(self) -> None:
        huge: str = '"' + "9" * (csv.field_size_limit() + 1) + '"'

        self.assertEqual(fund_prices(text=f"{HEADER}\n2026-01-02,{huge},1\n"), {})

    def test_crlf_still_reads(self) -> None:
        text: str = f"{HEADER}\r\n2026-01-02,18.5,12.0\r\n"

        self.assertEqual(
            fund_prices(text=text),
            {dt.date(2026, 1, 2): {"G Fund": 18.5, "L 2050": 12.0}},
        )


if __name__ == "__main__":
    unittest.main()
