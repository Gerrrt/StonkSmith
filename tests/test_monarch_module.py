"""Only the Monarch accounts named in config are recorded, and only when fresh.

Monarch aggregates everything, so an account SnapTrade already reads would be
counted twice; a connection that needs reconnecting keeps serving a frozen
balance; a name Monarch does not recognise would otherwise vanish silently.
The payloads below are the shapes Monarch's MCP tools returned on 2026-12-07,
with invented names, ids and figures.
"""

import datetime as dt
import unittest
from argparse import Namespace
from typing import Any
from unittest.mock import patch

from config_isolation import UserConfigMixin
from stonksmith.etc.config import get_monarch_accounts
from stonksmith.modules.monarch_module import (
    MonarchModule,
    account_holdings,
    select_accounts,
    sync_times,
)

NOW = dt.datetime(2026, 12, 7, 20, 0, tzinfo=dt.UTC)
NAME = "Ally | Example Brokerage"


def connection(**overrides: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "connection_id": "c-1",
        "institution_name": "Ally Bank",
        "provider": "plaid",
        "needs_reconnect": False,
        "sync_disabled": False,
        "accounts": [
            {
                "account_id": "A-1",
                "name": NAME,
                "institution": "Ally Bank",
                "last_synced_at": "2026-12-07 08:57:01.948926+00:00",
            }
        ],
    }
    entry.update(overrides)
    return entry


ACCOUNT: dict[str, Any] = {
    "id": "A-1",
    "name": NAME,
    "type": "Brokerage (Taxable)",
    "balance": 2000.0,
    "institution": "Ally Bank",
}

INVESTMENTS: list[dict[str, Any]] = [
    {
        "ticker": "VTI",
        "quantity": 6.0,
        "price": 250.0,
        "value": 2250.0,
        "account_holdings": [
            {"account_id": "A-1", "quantity": 4.0, "value": 1000.0},
            {"account_id": "OTHER", "quantity": 5.0, "value": 1250.0},
        ],
    }
]


def select(
    accounts: list[dict[str, Any]] | None = None,
    connections: list[dict[str, Any]] | None = None,
    wanted: list[str] | None = None,
    allow_stale: bool = False,
) -> tuple[list[dict[str, Any]], list[str]]:
    return select_accounts(
        [NAME] if wanted is None else wanted,
        [ACCOUNT] if accounts is None else accounts,
        sync_times([connection()] if connections is None else connections),
        now=NOW,
        max_age_days=3,
        allow_stale=allow_stale,
    )


class SelectTests(unittest.TestCase):
    def test_a_fresh_named_account_is_recorded_with_its_sync_date(self) -> None:
        rows, skipped = select()

        self.assertEqual(skipped, [])
        self.assertEqual(rows[0]["synced"], "2026-12-07")
        self.assertEqual(rows[0]["institution"], "Ally Bank")

    def test_a_connection_needing_reconnect_is_skipped_even_with_allow_stale(
        self,
    ) -> None:
        rows, skipped = select(
            connections=[connection(needs_reconnect=True)], allow_stale=True
        )

        self.assertEqual(rows, [])
        self.assertIn("reconnecting", skipped[0])

    def test_an_old_sync_is_skipped_unless_allowed(self) -> None:
        old = connection(
            accounts=[{"account_id": "A-1", "last_synced_at": "2026-11-01T00:00:00Z"}]
        )

        rows, skipped = select(connections=[old])
        self.assertEqual(rows, [])
        self.assertIn("36 days ago", skipped[0])

        rows, _ = select(connections=[old], allow_stale=True)
        self.assertEqual(rows[0]["synced"], "2026-11-01")

    def test_an_account_with_no_sync_time_is_not_dated_today(self) -> None:
        rows, skipped = select(connections=[])

        self.assertEqual(rows, [])
        self.assertIn("no sync time", skipped[0])

    def test_a_name_monarch_does_not_return_is_reported(self) -> None:
        rows, skipped = select(wanted=[NAME, "Ally | Typo"])

        self.assertEqual(len(rows), 1)
        self.assertIn("Ally | Typo", skipped[0])

    def test_only_named_accounts_are_considered(self) -> None:
        other = {**ACCOUNT, "id": "S-1", "name": "Schwab | Brokerage"}

        rows, _ = select(accounts=[ACCOUNT, other])

        self.assertEqual([row["id"] for row in rows], ["A-1"])


class HoldingsTests(unittest.TestCase):
    def test_only_this_accounts_share_of_a_security(self) -> None:
        held = account_holdings(INVESTMENTS, "A-1")

        self.assertEqual(len(held), 1)
        self.assertEqual(held[0].symbol, "VTI")
        self.assertEqual(held[0].units, 4.0)
        self.assertEqual(held[0].value, 1000.0)
        self.assertEqual(held[0].price, 250.0)

    def test_an_account_holding_nothing_has_no_rows(self) -> None:
        self.assertEqual(account_holdings(INVESTMENTS, "NONE"), [])


class _Log:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def _record(self, msg: Any) -> None:
        self.messages.append(str(msg))

    fail = success = highlight = display = _record


class _Db:
    def __init__(self) -> None:
        self.snapshots: list[dict[str, Any]] = []

    def save_snapshot(self, **kwargs: Any) -> int:
        self.snapshots.append(kwargs)
        return len(self.snapshots)

    def save_transactions(self, **kwargs: Any) -> int:
        del kwargs
        return 0

    # The rest of BrokerDbProtocol, which SnapshotDbProtocol extends.
    def get_credentials(self, filter_term: str | None = None) -> list[Any]:
        del filter_term
        return []

    def save_account_data(self, **kwargs: Any) -> None:
        del kwargs

    def shutdown_db(self) -> None:
        pass


class _Context:
    def __init__(self) -> None:
        self.db = _Db()
        self.log = _Log()
        self.args = Namespace(max_age_days=3, allow_stale=False)


class _Broker:
    broker = "Monarch"

    def __init__(self, investments_fail: bool = False) -> None:
        self.investments_fail = investments_fail
        self.asked: list[list[str]] = []

    def fetch_connections(self) -> list[dict[str, Any]]:
        fresh = (dt.datetime.now(tz=dt.UTC) - dt.timedelta(hours=1)).isoformat()
        return [connection(accounts=[{"account_id": "A-1", "last_synced_at": fresh}])]

    def fetch_accounts(self, names: list[str]) -> list[dict[str, Any]]:
        self.asked.append(names)
        return [ACCOUNT]

    def fetch_investments(self, names: list[str]) -> list[dict[str, Any]]:
        del names
        if self.investments_fail:
            raise RuntimeError("boom")
        return INVESTMENTS


class OnLoginTests(UserConfigMixin, unittest.TestCase):
    config_body = f"[MONARCH]\naccounts =\n    {NAME}\n"

    def _run(self, broker: Any) -> tuple[bool, _Context]:
        context = _Context()
        with patch("stonksmith.modules.monarch_module.sync", return_value=True):
            ok = MonarchModule().on_login(context=context, connection=broker)  # type: ignore[arg-type]
        return ok, context

    def test_the_named_account_is_written_keyed_on_monarchs_id(self) -> None:
        broker = _Broker()

        ok, context = self._run(broker)

        self.assertTrue(ok)
        self.assertEqual(broker.asked, [[NAME]])
        snapshot = context.db.snapshots[0]
        self.assertEqual(snapshot["account"].account_key, "monarch:A-1")
        self.assertEqual(snapshot["account"].source, "Ally Bank")
        self.assertEqual(snapshot["value"], 2000.0)
        self.assertEqual(len(snapshot["holdings"]), 1)

    def test_a_holdings_failure_still_records_the_balance(self) -> None:
        ok, context = self._run(_Broker(investments_fail=True))

        self.assertTrue(ok)
        self.assertEqual(context.db.snapshots[0]["holdings"], [])
        self.assertTrue(any("boom" in m for m in context.log.messages))

    def test_another_broker_is_refused(self) -> None:
        class Wrong:
            broker = "SnapTrade"

        ok, context = self._run(Wrong())

        self.assertFalse(ok)
        self.assertEqual(context.db.snapshots, [])


class NothingNamedTests(UserConfigMixin, unittest.TestCase):
    config_body = "[MONARCH]\naccounts =\n"

    def test_nothing_is_synced_until_something_is_named(self) -> None:
        context = _Context()

        ok = MonarchModule().on_login(context=context, connection=_Broker())  # type: ignore[arg-type]

        self.assertFalse(ok)
        self.assertEqual(context.db.snapshots, [])
        self.assertIn("[MONARCH] accounts", context.log.messages[0])


class GetterTests(UserConfigMixin, unittest.TestCase):
    config_body = f"[MONARCH]\naccounts =\n    {NAME}\n\n    Second | One\n"

    def test_one_name_per_line_and_blanks_dropped(self) -> None:
        self.assertEqual(get_monarch_accounts(), [NAME, "Second | One"])


if __name__ == "__main__":
    unittest.main()
