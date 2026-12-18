# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""A push into Wealthfolio saves only what it can name, and only to Wealthfolio.

``wealthfolio --push`` hands each account's snapshot to Wealthfolio's local MCP
server, so a nightly run refreshes the dashboard with nobody importing a file.
Two things make that worth a file of tests rather than a happy path.

**A snapshot replaces the day.** A position left out of it is a position sold,
and a position sent with an average cost of zero is booked as all gain. So:

* every position names an asset Wealthfolio already holds in that account, and
  an account with a symbol it does not hold is left alone, with nothing
  previewed or saved, rather than pushed short;
* a cost StonkSmith does not know is carried from Wealthfolio's stored
  position, never sent as zero;
* cash is sent as an explicit list, empty when there is none, because a
  missing list means "keep yesterday's";
* a preview with errors is never committed.

**The request carries a bearer token.** Wealthfolio takes port 8639 when it is
free and another when it is not, so whatever holds 8639 while Wealthfolio is
closed would be handed the token by a client that assumed it. So:

* the port comes only from Wealthfolio's lock file, which must be a regular
  file this user owns and nobody else can write, naming a live process;
* with no lock file, or a stale or untrusted one, no request is made at all;
* the client ignores proxy settings from the environment;
* a 401 is reported as a token to replace, and fails the run.

The fake server below speaks the JSON-RPC Wealthfolio's tools answer with,
built from their published schemas (crates/agent-tools in Wealthfolio's
repository, December 2026).
"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import httpx

from stonksmith.etc.wealthfolio import AccountExport, Export
from stonksmith.etc.wealthfolio_push import (
    APP_IDENTIFIER,
    NotRunning,
    app_data_dir,
    local_http,
    read_port,
    run_push,
)

TOKEN = "wfpat_test_token_not_real"

LABEL = "Schwab / Brokerage"
NAME = "Schwab Brokerage"


def exported(rows: list[list[str]], label: str = LABEL) -> Export:
    """An export of one account with these holdings rows."""

    return Export(
        accounts=(AccountExport(label=label, stem="schwab-brokerage", holdings=rows),)
    )


ROWS = [
    ["2026-12-09", "VTI", "10", "200", "USD"],
    ["2026-12-09", "BND", "5", "", "USD"],
    ["2026-12-09", "$CASH", "123.45", "", "USD"],
]


class FakeWealthfolio:
    """Wealthfolio's MCP server, as far as the push uses it."""

    def __init__(
        self,
        accounts: list[dict[str, Any]] | None = None,
        positions: list[dict[str, Any]] | None = None,
        preview_errors: list[str] | None = None,
        status: int = 200,
        listing: list[dict[str, Any]] | None = None,
    ) -> None:
        self.accounts = (
            accounts
            if accounts is not None
            else [
                {
                    "id": "acc-1",
                    "name": NAME,
                    "trackingMode": "HOLDINGS",
                    "provider": None,
                }
            ]
        )
        self.positions = (
            positions
            if positions is not None
            else [
                {"assetId": "a-vti", "symbol": "VTI", "averageCost": "190"},
                {"assetId": "a-bnd", "symbol": "BND", "averageCost": "71.5"},
            ]
        )
        self.preview_errors = preview_errors or []
        self.listing = (
            listing
            if listing is not None
            else [{"date": "2026-12-01"}, {"date": "2026-12-08"}]
        )
        self.status = status
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.requests: list[httpx.Request] = []

    def tool(self, name: str, args: dict[str, Any]) -> Any:
        self.calls.append((name, args))

        if name == "get_accounts":
            return {"accounts": self.accounts, "count": len(self.accounts)}

        if name == "get_holdings_snapshots" and "date" not in args:
            return {"snapshots": self.listing}

        if name == "get_holdings_snapshots":
            assert args["date"] == "2026-12-08", "the newest snapshot is read"
            return {"positions": self.positions, "cash": []}

        if name == "prepare_holdings_snapshot":
            return {
                "ready": not self.preview_errors,
                "errors": self.preview_errors,
                "summary": {"added": 0, "changed": 2, "unchanged": 0, "removed": 0},
            }

        if name == "commit_holdings_snapshot":
            return {"committed": True}

        raise AssertionError(f"unexpected tool {name}")

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)

        if request.url.path == "/health":
            return httpx.Response(
                200, json={"status": "ok", "server": "wealthfolio-mcp"}
            )

        if self.status != 200:
            return httpx.Response(self.status)

        body: dict[str, Any] = json.loads(request.content)

        if "id" not in body:
            return httpx.Response(202)

        if body["method"] == "initialize":
            return httpx.Response(
                200, json={"jsonrpc": "2.0", "id": body["id"], "result": {}}
            )

        payload = self.tool(body["params"]["name"], body["params"]["arguments"])

        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": body["id"],
                "result": {"content": [{"type": "text", "text": json.dumps(payload)}]},
            },
        )

    def factory(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handle))

    def tools_called(self) -> list[str]:
        return [name for name, _ in self.calls]


class LockFileCase(unittest.TestCase):
    """A scratch directory holding a lock file."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.lock = Path(self.tmp.name) / "mcp.lock"

    def write(self, data: Any, mode: int = 0o600) -> Path:
        text: str = data if isinstance(data, str) else json.dumps(data)
        self.lock.write_text(text, encoding="utf-8")
        self.lock.chmod(mode)
        return self.lock

    def good(self, port: Any = 8640, pid: Any = 4242) -> Path:
        return self.write(
            {
                "lockFileVersion": 1,
                "port": port,
                "pid": pid,
                "startedAt": "2026-12-09T00:00:00Z",
            }
        )


class ThePortComesOnlyFromATrustedLockFile(LockFileCase):
    def test_a_good_lock_file_gives_its_port(self) -> None:
        self.assertEqual(read_port(self.good(), alive=lambda pid: True), 8640)

    def test_no_lock_file_means_not_running(self) -> None:
        with self.assertRaises(NotRunning):
            read_port(self.lock, alive=lambda pid: True)

    def test_a_process_that_has_ended_means_not_running(self) -> None:
        with self.assertRaisesRegex(NotRunning, "left over"):
            read_port(self.good(), alive=lambda pid: False)

    @unittest.skipUnless(os.name == "posix", "modes are POSIX")
    def test_a_lock_file_others_can_write_is_not_trusted(self) -> None:
        self.good()
        self.lock.chmod(0o622)

        with self.assertRaisesRegex(NotRunning, "writable by other users"):
            read_port(self.lock, alive=lambda pid: True)

    @unittest.skipUnless(hasattr(os, "symlink"), "needs symlinks")
    def test_a_symlink_is_not_followed(self) -> None:
        real = Path(self.tmp.name) / "elsewhere.json"
        real.write_text(json.dumps({"lockFileVersion": 1, "port": 1, "pid": 1}))
        real.chmod(0o600)
        self.lock.symlink_to(real)

        with self.assertRaises(NotRunning):
            read_port(self.lock, alive=lambda pid: True)

    def test_what_is_not_a_lock_file_is_refused(self) -> None:
        for data in (
            "not json",
            "[" * 100_000,
            [],
            {"lockFileVersion": 2, "port": 8640, "pid": 1},
            {"lockFileVersion": 1, "port": True, "pid": 1},
            {"lockFileVersion": 1, "port": 0, "pid": 1},
            {"lockFileVersion": 1, "port": 70000, "pid": 1},
            {"lockFileVersion": 1, "port": "8640", "pid": 1},
            {"lockFileVersion": 1, "port": 8640, "pid": 0},
            {"lockFileVersion": 1, "port": 8640},
        ):
            with self.subTest(data=str(data)[:40]):
                self.write(data)

                with self.assertRaises(NotRunning):
                    read_port(self.lock, alive=lambda pid: True)

    def test_the_lock_file_is_where_tauri_puts_it(self) -> None:
        home = Path("/home/op")

        self.assertEqual(
            app_data_dir(platform="darwin", home=home),
            home / "Library" / "Application Support" / APP_IDENTIFIER,
        )

        with mock.patch.dict(os.environ, {"XDG_DATA_HOME": ""}):
            self.assertEqual(
                app_data_dir(platform="linux", home=home),
                home / ".local" / "share" / APP_IDENTIFIER,
            )


class TheTokenGoesNowhereElse(LockFileCase):
    def test_not_running_makes_no_request_and_is_not_a_failure(self) -> None:
        server = FakeWealthfolio()
        lines, failed = run_push(
            export=exported(ROWS),
            mapping={LABEL: NAME},
            token=TOKEN,
            lock=self.lock,
            http_factory=server.factory,
        )

        self.assertFalse(failed)
        self.assertEqual(server.requests, [])
        self.assertIn("Not pushed", "\n".join(lines))

    def test_something_else_on_the_port_is_never_sent_the_token(self) -> None:
        requests: list[httpx.Request] = []

        def squatter(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(200, json={"server": "not-wealthfolio"})

        _, failed = run_push(
            export=exported(ROWS),
            mapping={LABEL: NAME},
            token=TOKEN,
            lock=self.good(),
            http_factory=lambda: httpx.Client(transport=httpx.MockTransport(squatter)),
            alive=lambda pid: True,
        )

        self.assertFalse(failed)
        self.assertEqual([r.url.path for r in requests], ["/health"])
        self.assertNotIn("authorization", requests[0].headers)

    def test_the_token_goes_only_to_loopback_on_the_locked_port(self) -> None:
        server = FakeWealthfolio()
        run_push(
            export=exported(ROWS),
            mapping={LABEL: NAME},
            token=TOKEN,
            lock=self.good(port=8641),
            http_factory=server.factory,
            alive=lambda pid: True,
        )

        authorised = [r for r in server.requests if "authorization" in r.headers]

        self.assertTrue(authorised)

        for request in server.requests:
            self.assertEqual(request.url.host, "127.0.0.1")
            self.assertEqual(request.url.port, 8641)
            self.assertNotIn("origin", request.headers)

        for request in authorised:
            self.assertEqual(request.headers["authorization"], f"Bearer {TOKEN}")

    def test_the_client_ignores_proxy_settings(self) -> None:
        with mock.patch.dict(os.environ, {"HTTP_PROXY": "http://proxy.invalid:3128"}):
            client = local_http()

        with client:
            self.assertFalse(client.trust_env)
            self.assertFalse(client.follow_redirects)

    def test_a_refused_token_fails_and_says_to_replace_it(self) -> None:
        server = FakeWealthfolio(status=401)
        lines, failed = run_push(
            export=exported(ROWS),
            mapping={LABEL: NAME},
            token=TOKEN,
            lock=self.good(),
            http_factory=server.factory,
            alive=lambda pid: True,
        )

        self.assertTrue(failed)
        self.assertIn("refused the token", "\n".join(lines))
        self.assertNotIn(TOKEN, "\n".join(lines))

    def test_no_token_fails_before_anything_is_read(self) -> None:
        lines, failed = run_push(
            export=exported(ROWS), mapping={LABEL: NAME}, token=None, lock=self.lock
        )

        self.assertTrue(failed)
        self.assertIn("--set-token", lines[0])

    def test_nothing_named_pushes_nothing_and_is_not_a_failure(self) -> None:
        server = FakeWealthfolio()
        _, failed = run_push(
            export=exported(ROWS),
            mapping={},
            token=TOKEN,
            lock=self.good(),
            http_factory=server.factory,
            alive=lambda pid: True,
        )

        self.assertFalse(failed)
        self.assertEqual(server.requests, [])


class ASnapshotIsWholeOrNotSent(LockFileCase):
    def push(
        self, server: FakeWealthfolio, rows: list[list[str]] = ROWS, **kwargs: Any
    ) -> tuple[list[str], bool]:
        return run_push(
            export=exported(rows),
            mapping=kwargs.get("mapping", {LABEL: NAME}),
            token=TOKEN,
            lock=self.good(),
            http_factory=server.factory,
            alive=lambda pid: True,
        )

    def test_a_push_previews_then_saves_by_asset_id(self) -> None:
        server = FakeWealthfolio()
        lines, failed = self.push(server)

        self.assertFalse(failed, lines)
        self.assertEqual(
            server.tools_called()[-2:],
            ["prepare_holdings_snapshot", "commit_holdings_snapshot"],
        )
        _, saved = server.calls[-1]
        self.assertEqual(saved, server.calls[-2][1], "commit is the previewed snapshot")
        self.assertEqual(saved["accountId"], "acc-1")
        self.assertEqual(saved["date"], "2026-12-09")
        self.assertEqual(
            saved["positions"],
            [
                {"assetId": "a-vti", "quantity": 10.0, "averageCost": 200.0},
                {"assetId": "a-bnd", "quantity": 5.0, "averageCost": 71.5},
            ],
        )
        self.assertEqual(saved["cash"], [{"currency": "USD", "amount": 123.45}])

    def test_a_snapshot_kept_from_transactions_mode_is_not_read(self) -> None:
        # Wealthfolio lists every stored snapshot, but a Holdings account's
        # dated read finds only its own: asking for a CALCULATED date was
        # "No snapshot on <date>" for every account switched from Transactions.
        server = FakeWealthfolio(
            listing=[
                {"date": "2026-12-09", "source": "CALCULATED"},
                {"date": "2026-12-08", "source": "CSV_IMPORT"},
                {"date": "2026-12-01", "source": "CALCULATED"},
            ]
        )
        lines, failed = self.push(server)

        self.assertFalse(failed, lines)
        self.assertIn("commit_holdings_snapshot", server.tools_called())

    def test_only_calculated_snapshots_is_no_snapshot(self) -> None:
        server = FakeWealthfolio(
            listing=[{"date": "2026-12-09", "source": "CALCULATED"}]
        )
        lines, failed = self.push(server)

        self.assertTrue(failed)
        self.assertNotIn("No snapshot on", "\n".join(lines))
        self.assertNotIn("prepare_holdings_snapshot", server.tools_called())
        dated = [
            args
            for name, args in server.calls
            if name == "get_holdings_snapshots" and "date" in args
        ]
        self.assertEqual(dated, [])

    def test_an_unknown_cost_is_carried_not_zeroed(self) -> None:
        server = FakeWealthfolio()
        self.push(server)
        bnd = server.calls[-1][1]["positions"][1]

        self.assertEqual(bnd["averageCost"], 71.5)

    def test_no_cash_row_is_sent_as_no_cash_not_left_out(self) -> None:
        server = FakeWealthfolio()
        self.push(server, rows=ROWS[:2])

        self.assertEqual(server.calls[-1][1]["cash"], [])

    def test_a_new_symbol_leaves_the_account_alone(self) -> None:
        server = FakeWealthfolio()
        rows = [*ROWS, ["2026-12-09", "VXUS", "3", "60", "USD"]]
        lines, failed = self.push(server, rows=rows)

        self.assertTrue(failed)
        self.assertNotIn("prepare_holdings_snapshot", server.tools_called())
        self.assertNotIn("commit_holdings_snapshot", server.tools_called())
        self.assertIn("VXUS", "\n".join(lines))
        self.assertIn("import its holdings file", "\n".join(lines))

    def test_a_symbol_two_assets_share_is_not_guessed(self) -> None:
        server = FakeWealthfolio(
            positions=[
                {"assetId": "a-vti-1", "symbol": "VTI", "averageCost": "1"},
                {"assetId": "a-vti-2", "symbol": "VTI", "averageCost": "1"},
                {"assetId": "a-bnd", "symbol": "BND", "averageCost": "1"},
            ]
        )
        _, failed = self.push(server)

        self.assertTrue(failed)
        self.assertNotIn("commit_holdings_snapshot", server.tools_called())

    def test_a_preview_with_errors_is_never_saved(self) -> None:
        server = FakeWealthfolio(preview_errors=["VTI: quantity must be positive"])
        lines, failed = self.push(server)

        self.assertTrue(failed)
        self.assertIn("prepare_holdings_snapshot", server.tools_called())
        self.assertNotIn("commit_holdings_snapshot", server.tools_called())
        self.assertIn("quantity must be positive", "\n".join(lines))

    def test_an_account_that_cannot_take_a_snapshot_is_refused(self) -> None:
        for account, reason in (
            ({"trackingMode": "TRANSACTIONS"}, "does not track holdings"),
            ({"provider": "SNAPTRADE"}, "broker connection"),
        ):
            with self.subTest(reason=reason):
                server = FakeWealthfolio(
                    accounts=[
                        {
                            "id": "acc-1",
                            "name": NAME,
                            "trackingMode": "HOLDINGS",
                            "provider": None,
                            **account,
                        }
                    ]
                )
                lines, failed = self.push(server)

                self.assertTrue(failed)
                self.assertIn(reason, "\n".join(lines))
                self.assertNotIn("prepare_holdings_snapshot", server.tools_called())

    def test_two_accounts_with_the_name_are_not_guessed(self) -> None:
        twin = {"id": "x", "name": NAME, "trackingMode": "HOLDINGS"}
        server = FakeWealthfolio(accounts=[twin, {**twin, "id": "y"}])
        lines, failed = self.push(server)

        self.assertTrue(failed)
        self.assertIn("2 accounts named", "\n".join(lines))

    def test_a_label_the_workspace_lacks_fails(self) -> None:
        server = FakeWealthfolio()
        lines, failed = self.push(
            server, mapping={LABEL: NAME, "Nowhere / Gone": "Gone"}
        )

        self.assertTrue(failed)
        self.assertIn("Nowhere / Gone: no such account", "\n".join(lines))
        self.assertIn("commit_holdings_snapshot", server.tools_called())

    def test_the_printout_states_no_quantity_or_money(self) -> None:
        server = FakeWealthfolio()
        lines, _ = self.push(server)
        text = "\n".join(lines)

        for figure in ("123.45", "200", "71.5", "10.0"):
            self.assertNotIn(figure, text)


class TheConfigAndTheToken(unittest.TestCase):
    def test_the_mapping_splits_on_the_last_equals_and_reports_the_rest(self) -> None:
        from stonksmith.etc.config import get_wealthfolio_accounts

        parser = __import__("configparser").ConfigParser()
        parser.read_string(
            "[WEALTHFOLIO]\naccounts =\n"
            "    Schwab / A=B Trust = A-B Trust\n"
            "    Fidelity / 401k = Work 401k\n"
            "    no separator here\n"
            "    = Nameless\n"
        )

        with mock.patch("stonksmith.etc.config.get_config", return_value=parser):
            mapping, refused = get_wealthfolio_accounts()

        self.assertEqual(
            mapping,
            {"Schwab / A=B Trust": "A-B Trust", "Fidelity / 401k": "Work 401k"},
        )
        self.assertEqual(len(refused), 2)

    def test_the_token_comes_from_a_prompt_into_the_keyring(self) -> None:
        from stonksmith.etc.stonksmithdb import _store_wealthfolio_token

        with mock.patch("stonksmith.etc.secrets.set_secret") as stored:
            self.assertTrue(_store_wealthfolio_token(ask=lambda prompt: f" {TOKEN}\n"))

        stored.assert_called_once_with(key="wealthfolio:token", secret=TOKEN)

    def test_an_empty_answer_stores_nothing(self) -> None:
        from stonksmith.etc.stonksmithdb import _store_wealthfolio_token

        with mock.patch("stonksmith.etc.secrets.set_secret") as stored:
            self.assertFalse(_store_wealthfolio_token(ask=lambda prompt: "  "))

        stored.assert_not_called()


if __name__ == "__main__":
    unittest.main()
