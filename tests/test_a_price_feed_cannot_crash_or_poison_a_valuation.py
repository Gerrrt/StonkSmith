# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""A malformed chart payload raises QuotesUnavailable, and nothing else.

``daily_closes()`` and ``dividend_events()`` promise one exception, and every
caller -- the manual broker, the Ally module, the dividend report -- catches
that one by name to decide that a symbol has no quote today and carry on. Any
other exception is a traceback that ends the run for every account after it.

A mutation fuzzer run against both functions (see docs/pentest-report.md,
finding SS-04) found eleven distinct ways out of that contract: a ``chart`` or
``result`` that is a string or a number instead of an object (AttributeError,
KeyError, TypeError), an offset or timestamp too large for a date
(OverflowError), a NaN timestamp (ValueError), a ``dividends`` that is a list.

The same run found the quieter failure. ``float()`` accepts ``NaN``,
``Infinity``, ``true`` and the string ``"12.5"``, and Python's ``json`` reads
the first two as literals. A close of NaN priced a position at NaN, which every
sum downstream then became; a close of zero or below priced it at nothing. Both
returned normally, which is worse than raising.

The fixed cases pin each class the fuzzer found. The seeded loop at the end is
a small, deterministic replay of the fuzzer, so a new way out of the contract
fails here rather than at 2 a.m. in a LaunchAgent log.
"""

import json
import math
import random
import unittest
from typing import Any

from stonksmith.helpers.quotes import QuotesUnavailable, daily_closes, dividend_events

STAMP = 1785936600


def chart(**series: Any) -> str:
    """
    A chart payload whose one series carries these fields over a good default.
    :return: The payload as JSON
    :rtype: str
    """

    base: dict[str, Any] = {
        "meta": {"gmtoffset": -14400},
        "timestamp": [STAMP],
        "indicators": {"quote": [{"close": [100.0]}]},
        "events": {"dividends": {str(STAMP): {"amount": 0.5}}},
    }
    base.update(series)
    return json.dumps({"chart": {"result": [base], "error": None}})


#: Payloads that are not charts in some structural way. Each was a traceback.
MALFORMED: dict[str, str] = {
    "chart is a string": json.dumps({"chart": "-3600"}),
    "result is a number": json.dumps({"chart": {"result": -1, "error": None}}),
    "result is an object": json.dumps({"chart": {"result": {"a": 1}, "error": None}}),
    "series is a list": json.dumps({"chart": {"result": [[1]], "error": None}}),
    "offset overflows": chart(meta={"gmtoffset": 2**70}),
    "offset is infinite": chart(meta={"gmtoffset": float("inf")}),
    "timestamp is a number": chart(timestamp=1e308),
    "timestamp overflows": chart(timestamp=[2**70]),
    "timestamp is NaN": chart(timestamp=[float("nan")]),
    "timestamp is a list": chart(timestamp=[[1]]),
}

#: Closes that parse and must not be a price.
NOT_A_PRICE: dict[str, Any] = {
    "NaN": float("nan"),
    "Infinity": float("inf"),
    "zero": 0,
    "negative": -12.5,
    "a string": "12.5",
    "true": True,
}


class MalformedChartTests(unittest.TestCase):
    """Every structural fault is QuotesUnavailable."""

    def test_closes(self) -> None:
        for name, payload in MALFORMED.items():
            with self.subTest(name), self.assertRaises(QuotesUnavailable):
                daily_closes(payload=payload)

    def test_dividends(self) -> None:
        # Only the faults dividend_events reads: it takes no closes and skips
        # a bad ex-date by design.
        for name in (
            "chart is a string",
            "result is a number",
            "result is an object",
            "series is a list",
            "offset overflows",
            "offset is infinite",
        ):
            with self.subTest(name), self.assertRaises(QuotesUnavailable):
                dividend_events(payload=MALFORMED[name])

    def test_a_dividends_field_that_is_not_a_mapping(self) -> None:
        for shape in ([1], 1e308, "x"):
            with self.subTest(shape=shape), self.assertRaises(QuotesUnavailable):
                dividend_events(payload=chart(events={"dividends": shape}))


class PoisonedPriceTests(unittest.TestCase):
    """A close that is not a positive finite number is never a price."""

    def test_refused_not_returned(self) -> None:
        for name, close in NOT_A_PRICE.items():
            payload = chart(indicators={"quote": [{"close": [close]}]})
            with self.subTest(name), self.assertRaises(QuotesUnavailable):
                daily_closes(payload=payload)

    def test_a_null_close_is_still_skipped_not_refused(self) -> None:
        # The ordinary mid-session shape, which must stay an empty answer.
        payload = chart(indicators={"quote": [{"close": [None]}]})
        self.assertEqual(daily_closes(payload=payload), {})

    def test_a_dividend_that_is_not_a_finite_amount_is_refused(self) -> None:
        for amount in (float("nan"), float("inf"), [], "0.5"):
            payload = chart(events={"dividends": {str(STAMP): {"amount": amount}}})
            with self.subTest(amount=amount), self.assertRaises(QuotesUnavailable):
                dividend_events(payload=payload)

    def test_an_integer_too_large_for_a_float_is_refused(self) -> None:
        # JSON integers are unbounded, and math.isfinite raises on one that
        # will not fit in a float rather than answering.
        payload = chart(indicators={"quote": [{"close": [10**400]}]})
        with self.assertRaises(QuotesUnavailable):
            daily_closes(payload=payload)

        payload = chart(events={"dividends": {str(STAMP): {"amount": 10**400}}})
        with self.assertRaises(QuotesUnavailable):
            dividend_events(payload=payload)

    def test_an_event_that_is_not_a_mapping_is_refused(self) -> None:
        # Skipping it would return an empty result, which the dividend refresh
        # records as "paid nothing" over the figure it already had.
        for event in ([1], 1, "x"):
            payload = chart(events={"dividends": {str(STAMP): event}})
            with self.subTest(event=event), self.assertRaises(QuotesUnavailable):
                dividend_events(payload=payload)

    def test_a_falsy_but_malformed_field_is_refused(self) -> None:
        # [], 0 and false are present and wrong. Read with `or {}`, they were
        # "no dividends", and the refresh wrote that over a known figure.
        for bad in ([], 0, False, "x"):
            with self.subTest(events=bad), self.assertRaises(QuotesUnavailable):
                dividend_events(payload=chart(events=bad))

            with self.subTest(dividends=bad), self.assertRaises(QuotesUnavailable):
                dividend_events(payload=chart(events={"dividends": bad}))

    def test_absent_or_null_fields_are_still_nothing_paid(self) -> None:
        for events in (None, {}, {"dividends": None}, {"dividends": {}}):
            with self.subTest(events=events):
                self.assertEqual(dividend_events(payload=chart(events=events)), {})

    def test_a_null_event_is_still_nothing_paid(self) -> None:
        payload = chart(events={"dividends": {str(STAMP): None}})
        self.assertEqual(dividend_events(payload=payload), {})

    def test_two_amounts_that_sum_past_a_float_are_refused(self) -> None:
        # Each is finite; the per-day total is not. Same day, two stamps.
        payload = chart(
            events={
                "dividends": {
                    str(STAMP): {"amount": 1e308},
                    str(STAMP + 60): {"amount": 1e308},
                }
            }
        )
        with self.assertRaises(QuotesUnavailable):
            dividend_events(payload=payload)


#: Leaves the replay below substitutes into a good payload.
_ATOMS: tuple[Any, ...] = (
    None,
    True,
    0,
    -1,
    1e308,
    float("nan"),
    float("inf"),
    2**70,
    "",
    "x",
    "1",
    [],
    {},
    [None],
    {"a": 1},
)


def _mutate(value: Any, rng: random.Random) -> Any:
    if isinstance(value, dict) and value and rng.random() < 0.7:
        key = rng.choice(list(value))
        return {**value, key: _mutate(value[key], rng)}
    if isinstance(value, list) and value and rng.random() < 0.7:
        index = rng.randrange(len(value))
        return [*value[:index], _mutate(value[index], rng), *value[index + 1 :]]
    return rng.choice(_ATOMS)


class SeededReplayTests(unittest.TestCase):
    """A deterministic slice of the fuzzer that found the cases above."""

    def test_only_the_promised_exception_and_only_finite_prices(self) -> None:
        rng = random.Random(530)
        good = json.loads(chart())

        for _ in range(3000):
            payload = json.dumps(_mutate(good, rng))

            for parse in (daily_closes, dividend_events):
                try:
                    found = parse(payload=payload)
                except QuotesUnavailable:
                    continue

                for value in found.values():
                    self.assertTrue(math.isfinite(value), (parse.__name__, payload))

                if parse is daily_closes:
                    self.assertTrue(all(v > 0 for v in found.values()), payload)


if __name__ == "__main__":
    unittest.main()
