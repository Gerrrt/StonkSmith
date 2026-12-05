"""Mutation-fuzz the parsers that read text someone else wrote.

The harness behind docs/pentest-report.md. Every parser here reads content
from outside the machine -- a price feed, a TSP statement or price file, the
DFAS pay table, a scraped Ally page -- and each one makes a promise about how it
fails: return None, return an empty result, or raise one named exception. This
breaks that content in random ways and reports every input that broke the
promise instead, plus every result carrying NaN or infinity, which is the
quieter way a parser fails a valuation.

Pure Python, standard library plus what the project already depends on, and
seeded, so a finding replays exactly:

    uv run python scripts/fuzz_parsers.py --seed 1 --iterations 20000
    uv run python scripts/fuzz_parsers.py --only quotes.daily_closes

It writes nothing and touches no network. Seeds are the test fixtures under
tests/, all synthetic. Exit status is 1 when anything was found.
"""

import argparse
import collections
import dataclasses
import json
import math
import random
import sys
import traceback
import warnings
from collections.abc import Callable
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup

from stonksmith.helpers import ally, dfas, normalize, quotes, tsp

TESTS = Path(__file__).resolve().parent.parent / "tests"

#: Fragments spliced into the seeds: separators, signs, overflow, impossible
#: dates, markup that closes the structure early, and invisible characters.
TOKENS: tuple[str, ...] = (
    "", "\n", ",", "$", "-", "(", ")", "NaN", "inf", "1e400", "9" * 400,
    "\x00", chr(0xA0), "1,234.56", "1.234,56", "%", "<td>", "</tr>", "<tr>",
    "</table>", "<th>", "W-2", "O-6", "12/31/2024", "02-30-2026", "00-01-2024",
    "Units", "Share Price", "\t", "L 2050", "G Fund", chr(0x2013),
)  # fmt: skip

#: Leaves substituted into a good chart payload.
ATOMS: tuple[Any, ...] = (
    None, True, 0, -1, 1e308, float("nan"), float("inf"), 2**70, 10**400, "", "x", "1",
    [], {}, [None], {"a": 1},
)  # fmt: skip


class Fuzzer:
    """One seeded source of broken inputs."""

    def __init__(self, seed: int) -> None:
        self.rng = random.Random(seed)  # noqa: S311 -- reproducible, not secret
        self.seeds: dict[str, str] = {
            name: (TESTS / name).read_text(encoding="utf-8")
            for name in (
                "tsp_prices.csv",
                "tsp_statement.txt",
                "tsp_statement_multifund.txt",
                "tsp_statement_transfer.txt",
                "dfas_basic_pay_wo.html",
                "ally_holdings.html",
            )
        }

    def mutate(self, text: str) -> str:
        """
        :param text: A well-formed seed
        :return: The seed with one to eight splices, cuts, copies or swaps
        :rtype: str
        """

        chars: list[str] = list(text)

        for _ in range(self.rng.randint(1, 8)):
            if not chars:
                chars = list(self.rng.choice(TOKENS))
                continue

            at: int = self.rng.randrange(len(chars))
            roll: float = self.rng.random()

            if roll < 0.3:
                chars[at : at + self.rng.randint(0, 20)] = list(self.rng.choice(TOKENS))
            elif roll < 0.5:
                del chars[at : at + self.rng.randint(1, 200)]
            elif roll < 0.7:
                start: int = self.rng.randrange(len(chars))
                chars[at:at] = chars[start : start + self.rng.randint(1, 100)]
            else:
                chars[at] = chr(self.rng.randrange(32, 0x2FFF))

        return "".join(chars)

    def short(self) -> str:
        """
        :return: A few tokens and characters, the shape of one scraped cell
        :rtype: str
        """

        pool: list[str] = [*TOKENS, *"0123456789.,-$ ()abcEe"]
        return "".join(self.rng.choice(pool) for _ in range(self.rng.randint(0, 8)))

    def statement(self) -> str:
        """
        :return: A broken TSP statement
        :rtype: str
        """

        name: str = self.rng.choice(
            ["tsp_statement.txt", "tsp_statement_multifund.txt",
             "tsp_statement_transfer.txt"]
        )  # fmt: skip
        return self.mutate(text=self.seeds[name])

    def soup(self, name: str) -> BeautifulSoup:
        """
        :param name: The HTML seed
        :return: It, broken and parsed
        :rtype: BeautifulSoup
        """

        return BeautifulSoup(self.mutate(text=self.seeds[name]), "html.parser")

    def chart(self) -> str:
        """
        :return: A chart payload with one leaf somewhere replaced
        :rtype: str
        """

        good: dict[str, Any] = {
            "chart": {
                "result": [
                    {
                        "meta": {"gmtoffset": -18000},
                        "timestamp": [1700000000, 1700086400],
                        "indicators": {"quote": [{"close": [10.0, None]}]},
                        "events": {"dividends": {"1700000000": {"amount": 0.5}}},
                    }
                ],
                "error": None,
            }
        }
        return json.dumps(self._leaf(value=good))

    def _leaf(self, value: Any) -> Any:
        if isinstance(value, dict) and value and self.rng.random() < 0.7:
            key: str = self.rng.choice(list(value))
            return {**value, key: self._leaf(value=value[key])}

        if isinstance(value, list) and value and self.rng.random() < 0.7:
            at: int = self.rng.randrange(len(value))
            return [*value[:at], self._leaf(value=value[at]), *value[at + 1 :]]

        return self.rng.choice(ATOMS)

    def targets(self) -> dict[str, tuple[Callable[[], Any], tuple[type, ...], int]]:
        """
        Each parser, a way to call it on broken input, the exceptions it is
        allowed to raise, and how much of the iteration budget it gets.
        :return: {name: (call, allowed exceptions, weight divisor)}
        :rtype: dict[str, tuple[Callable[[], Any], tuple[type, ...], int]]
        """

        f = self
        q = (quotes.QuotesUnavailable,)
        return {
            "quotes.daily_closes": (lambda: quotes.daily_closes(f.chart()), q, 1),
            "quotes.dividend_events": (lambda: quotes.dividend_events(f.chart()), q, 1),
            "normalize.to_amount": (lambda: normalize.to_amount(f.short()), (), 1),
            "normalize.to_iso_date": (lambda: normalize.to_iso_date(f.short()), (), 1),
            "normalize.to_currency": (lambda: normalize.to_currency(f.short()), (), 1),
            "tsp.to_number": (lambda: tsp.to_number(f.short()), (), 1),
            "tsp.fund_prices": (
                lambda: tsp.fund_prices(f.mutate(f.seeds["tsp_prices.csv"])),
                (),
                1,
            ),
            "tsp.statement_period": (
                lambda: tsp.statement_period(f.statement()),
                (),
                1,
            ),
            "tsp.statement_funds": (lambda: tsp.statement_funds(f.statement()), (), 1),
            "tsp.sole_position": (lambda: tsp.sole_position(f.statement()), (), 1),
            "tsp.employer_total": (lambda: tsp.employer_total(f.statement()), (), 1),
            "tsp.fund_values": (
                lambda: tsp.fund_values(
                    f.statement(),
                    f.rng.choice(["Units", "Share Price", ""]),
                    f.rng.randint(0, 6),
                ),
                (),
                1,
            ),
            "dfas.normalize_grade": (lambda: dfas.normalize_grade(f.short()), (), 1),
            "dfas.basic_pay_table": (
                lambda: dfas.basic_pay_table(
                    f.mutate(f.seeds["dfas_basic_pay_wo.html"])
                ),
                (),
                20,
            ),
            "dfas.effective_date": (
                lambda: dfas.effective_date(
                    f.mutate(f.seeds["dfas_basic_pay_wo.html"])
                ),
                (),
                20,
            ),
            "ally.holdings": (
                lambda: ally.holdings(f.soup("ally_holdings.html")),
                (),
                20,
            ),
            "ally.account_balances": (
                lambda: ally.account_balances(f.soup("ally_holdings.html")),
                (),
                20,
            ),
            "ally.sidebar_accounts": (
                lambda: ally.sidebar_accounts(f.soup("ally_holdings.html")),
                (),
                20,
            ),
        }


def non_finite(value: Any) -> bool:
    """
    :param value: Whatever a parser returned
    :return: Whether NaN or infinity is anywhere inside it
    :rtype: bool
    """

    if isinstance(value, float):
        return not math.isfinite(value)

    if isinstance(value, dict):
        return any(non_finite(v) for v in value.values())

    if isinstance(value, list | tuple):
        return any(non_finite(v) for v in value)

    # ally.holdings() returns Holding records, whose amounts are fields.
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return any(
            non_finite(getattr(value, field.name))
            for field in dataclasses.fields(value)
        )

    return False


def run(seed: int, iterations: int, only: list[str]) -> collections.Counter:
    """
    :param seed: The RNG seed
    :param iterations: Inputs per cheap target; HTML targets get a twentieth
    :param only: Target names to restrict to, or empty for all
    :return: {(target, finding, where): count}, with one example printed each
    :rtype: collections.Counter
    """

    fuzzer = Fuzzer(seed=seed)
    found: collections.Counter = collections.Counter()

    for name, (call, allowed, divisor) in fuzzer.targets().items():
        if only and name not in only:
            continue

        for _ in range(max(1, iterations // divisor)):
            try:
                result: Any = call()

            except allowed:
                continue

            # Broad on purpose: finding every escape is the point.
            except Exception as e:
                frame = traceback.extract_tb(e.__traceback__)[-1]
                key = (
                    name,
                    type(e).__name__,
                    f"{Path(frame.filename).name}:{frame.lineno}",
                )

                if key not in found:
                    print(f"{key}: {e!s:.120}")

                found[key] += 1
                continue

            if non_finite(value=result):
                key = (name, "non-finite result", "")

                if key not in found:
                    print(f"{key}: {result!r:.120}")

                found[key] += 1

    return found


def main() -> int:
    """
    :return: 1 when anything was found, else 0
    :rtype: int
    """

    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--iterations", type=int, default=5000)
    parser.add_argument("--only", nargs="*", default=[])
    args = parser.parse_args()

    # bs4 warns about markup that looks like a filename or URL, which is the
    # fuzzer working as intended.
    warnings.simplefilter("ignore")
    found = run(seed=args.seed, iterations=args.iterations, only=args.only)

    for key, count in sorted(found.items()):
        print(f"{count:>7}  {key}")

    print(f"{len(found)} distinct finding(s)")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
