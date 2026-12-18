# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""A one-fund Monarch account named in shares_from_balance takes its shares from
the balance.

Some aggregator connections give Monarch a market value and no positions, so
the positions are typed into Monarch by hand and fall behind every purchase.
The first live push showed one: the balance was the whole account and the
hand-typed shares were less than half of it, so the dashboard showed the rest
as cash that was never there.

So the invariants:

* for a named account holding one priced fund, the shares are the balance over
  the price, to three places, and the value is the balance;
* anything one balance cannot be split into -- two positions, no price, no
  balance -- is left as Monarch has it, and says why;
* an account not named is untouched, whatever its numbers.
"""

import unittest
from typing import Any
from unittest.mock import patch

from config_isolation import UserConfigMixin
from stonksmith.etc.config import get_monarch_shares_from_balance
from stonksmith.etc.records import Holding
from stonksmith.modules.monarch_module import MonarchModule, shares_from_balance
from test_monarch_module import ACCOUNT, NAME, _Broker, _Context

FUND = Holding(symbol="VFIAX", units=50.0, price=20.0, value=1000.0)


class TheArithmetic(unittest.TestCase):
    def test_the_shares_are_the_balance_over_the_price(self) -> None:
        held, why = shares_from_balance(
            [Holding(symbol="VFIAX", units=50.0, price=12.5, value=625.0)],
            1234.56,
        )

        self.assertIsNone(why)
        self.assertEqual(held[0].units, 98.765)
        self.assertEqual(held[0].value, 1234.56)
        self.assertEqual(held[0].symbol, "VFIAX")

    def test_two_positions_are_left_alone(self) -> None:
        cash = Holding(symbol="USD-USD", units=5.0, price=1.0, value=5.0)
        held, why = shares_from_balance([FUND, cash], 2000.0)

        self.assertEqual(held, [FUND, cash])
        self.assertIn("2 positions", why or "")

    def test_no_price_or_no_balance_is_left_alone(self) -> None:
        unpriced = Holding(symbol="VFIAX", units=50.0, price=None, value=1000.0)

        self.assertIsNotNone(shares_from_balance([unpriced], 2000.0)[1])
        self.assertIsNotNone(shares_from_balance([FUND], None)[1])
        self.assertIsNotNone(shares_from_balance([FUND], 0.0)[1])
        self.assertIsNotNone(shares_from_balance([], 2000.0)[1])


def run_sync() -> _Context:
    context = _Context()
    with patch("stonksmith.modules.monarch_module.sync", return_value=True):
        MonarchModule().on_login(context=context, connection=_Broker())  # type: ignore[arg-type]
    return context


class NamedAccounts(UserConfigMixin, unittest.TestCase):
    config_body = (
        f"[MONARCH]\naccounts =\n    {NAME}\nshares_from_balance =\n    {NAME}\n"
    )

    def test_the_named_account_records_the_derived_shares(self) -> None:
        snapshot: dict[str, Any] = run_sync().db.snapshots[0]
        (holding,) = snapshot["holdings"]

        # ACCOUNT's balance over VTI's price in test_monarch_module.
        self.assertEqual(holding.units, round(ACCOUNT["balance"] / 250.0, 3))
        self.assertEqual(holding.value, ACCOUNT["balance"])

    def test_the_getter_reads_one_name_per_line(self) -> None:
        self.assertEqual(get_monarch_shares_from_balance(), [NAME])


class UnnamedAccounts(UserConfigMixin, unittest.TestCase):
    config_body = f"[MONARCH]\naccounts =\n    {NAME}\n"

    def test_monarchs_shares_are_kept(self) -> None:
        (holding,) = run_sync().db.snapshots[0]["holdings"]

        self.assertEqual(holding.units, 4.0)
        self.assertEqual(holding.value, 1000.0)


class AnAccountThatCannotBeSplit(UserConfigMixin, unittest.TestCase):
    config_body = (
        f"[MONARCH]\naccounts =\n    {NAME}\nshares_from_balance =\n    {NAME}\n"
    )

    def test_it_is_kept_and_reported(self) -> None:
        class TwoFunds(_Broker):
            def fetch_investments(self, names: list[str]) -> list[dict[str, Any]]:
                del names
                return [
                    {
                        "ticker": ticker,
                        "price": 10.0,
                        "account_holdings": [
                            {"account_id": "A-1", "quantity": 1.0, "value": 10.0}
                        ],
                    }
                    for ticker in ("VTI", "BND")
                ]

        context = _Context()
        with patch("stonksmith.modules.monarch_module.sync", return_value=True):
            MonarchModule().on_login(context=context, connection=TwoFunds())  # type: ignore[arg-type]

        self.assertEqual(
            [h.units for h in context.db.snapshots[0]["holdings"]], [1.0, 1.0]
        )
        self.assertTrue(
            any("not worked out" in m for m in context.log.messages),
            context.log.messages,
        )


if __name__ == "__main__":
    unittest.main()
