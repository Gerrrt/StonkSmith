# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""A stored baseline the brief cannot trust reads as no baseline at all.

``read_baseline()`` promises "every failure answers None", so a bad file costs
one morning's comparison and renders a first brief. Only ``json.loads`` sat
inside its ``try``, though: the version matched and everything after it was
believed. So a ``totals`` that was a list, or a holding missing ``broker``,
raised out of the brief entirely, and a total of NaN or a value of ``"x"``
loaded and became the morning's delta -- the "number rather than a message"
the docstring names as the thing to avoid.

Found by a project Semgrep rule written from the fuzzing results
(``untrusted-or-empty-iteration``; docs/fuzzing-and-sast.md, FZ-08), then
confirmed by the coverage-guided fuzzer once the baseline's keys were in its
dictionary. Reverting the fix fails all but the last test.
"""

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from stonksmith.etc.brief import BASELINE_VERSION, read_baseline

HOLDING: dict[str, Any] = {
    "broker": "manual",
    "account_key": "manual:trust",
    "symbol": "VTI",
    "value": 1200.0,
    "units": 4.0,
}


class BaselineShapeTests(unittest.TestCase):
    def read(self, **fields: Any) -> Any:
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "baseline.json"
            text: str = json.dumps({"version": BASELINE_VERSION, **fields})
            path.write_text(text, encoding="utf-8")
            return read_baseline(path=path)

    def test_a_wrong_shape_is_no_baseline(self) -> None:
        for fields in (
            {"totals": [1]},
            {"totals": "USD"},
            {"holdings": 3},
            {"holdings": [{"broker": "manual"}]},
            {"holdings": ["VTI"]},
        ):
            with self.subTest(fields=fields):
                self.assertIsNone(self.read(**fields))

    def test_a_number_that_is_not_a_finite_number_is_no_baseline(self) -> None:
        for fields in (
            {"totals": {"USD": "nan"}},
            {"totals": {"USD": "12"}},
            {"totals": {"USD": None}},
            {"totals": {"USD": True}},
            {"holdings": [{**HOLDING, "value": "x"}]},
            {"holdings": [{**HOLDING, "units": [4]}]},
        ):
            with self.subTest(fields=fields):
                self.assertIsNone(self.read(**fields))

    def test_json_infinity_is_no_baseline(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "baseline.json"
            path.write_text(
                f'{{"version": {BASELINE_VERSION}, "totals": {{"USD": Infinity}}}}',
                encoding="utf-8",
            )

            self.assertIsNone(read_baseline(path=path))

    def test_a_good_baseline_still_reads(self) -> None:
        found = self.read(totals={"USD": 5}, holdings=[{**HOLDING, "units": None}])

        self.assertIsNotNone(found)
        self.assertEqual(found.totals, {"USD": 5.0})
        mark = found.holdings[("manual", "manual:trust", "VTI")]
        self.assertEqual((mark.value, mark.units), (1200.0, None))


if __name__ == "__main__":
    unittest.main()
