# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""A scheduled step that failed, or needs a sign-in, reaches a person that night.

The databases only show what a step wrote. A Wealthfolio push that fails writes
none, so the dashboard stops moving while every account reads fresh; a refused
token, a Monarch connection that needs reconnecting and a disabled SnapTrade
connection all show up only a week later, as `stale`. Each step therefore
writes how it went to ~/.stonksmith/health.json, and `alerts` reads it.

What is pinned here: the file round-trips and fails soft; each place that knows
a person is needed says so; `alerts` turns a failure into a failure alert and a
needed person into a sign-in alert, keeps account names off the banner, and
ignores the outcome of a step that no longer runs.
"""

import datetime as dt
import json
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx

import stonksmith.etc.paths as etc_paths
from config_isolation import UserConfigMixin
from keyring_isolation import MemoryKeyringMixin
from stonksmith.etc import alerts, health
from stonksmith.etc.config import AlertSettings, get_alerts
from stonksmith.etc.demo import seed_home, write_history
from stonksmith.etc.health import PUSH_STEP, StepHealth
from stonksmith.etc.portfolio import Portfolio
from stonksmith.etc.stonksmithdb import StonkSmithDBMenu
from stonksmith.main import record_health
from stonksmith.modules import monarch_module, snaptrade_module
from test_wealthfolio_push_saves_only_what_it_can_name import (
    LABEL,
    NAME,
    ROWS,
    TOKEN,
    FakeWealthfolio,
    exported,
)

TODAY = dt.date(2026, 12, 19)
NIGHT = dt.datetime(2026, 12, 19, 23, 30, tzinfo=dt.UTC)


def empty() -> Portfolio:
    """A workspace with nothing in it, so only the run rule can fire."""

    return Portfolio()


class TheFileRoundTripsAndFailsSoft(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "health.json"

    def test_a_step_reads_back_as_it_was_written(self) -> None:
        health.record(
            path=self.path,
            workspace="default",
            step=PUSH_STEP,
            ok=False,
            needs=["Sign in."],
            now=NIGHT,
        )

        self.assertEqual(
            health.read(path=self.path, workspace="default"),
            {PUSH_STEP: StepHealth(at=NIGHT, ok=False, needs=("Sign in.",))},
        )

    def test_it_is_owner_only(self) -> None:
        # The reasons can name accounts, like alerts.json beside it.
        health.record(path=self.path, workspace="default", step="broker:tsp", ok=True)

        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

    def test_workspaces_and_steps_do_not_overwrite_each_other(self) -> None:
        for workspace, step in (
            ("default", "broker:tsp"),
            ("default", PUSH_STEP),
            ("other", PUSH_STEP),
        ):
            health.record(
                path=self.path, workspace=workspace, step=step, ok=True, now=NIGHT
            )

        health.record(
            path=self.path, workspace="other", step=PUSH_STEP, ok=False, now=NIGHT
        )

        default = health.read(path=self.path, workspace="default")
        self.assertEqual(set(default), {"broker:tsp", PUSH_STEP})
        self.assertTrue(default[PUSH_STEP].ok)
        self.assertFalse(health.read(path=self.path, workspace="other")[PUSH_STEP].ok)

    def test_reasons_are_capped(self) -> None:
        health.record(
            path=self.path,
            workspace="default",
            step="broker:snaptrade",
            ok=True,
            needs=[f"reason {n}" for n in range(30)],
        )

        outcome = health.read(path=self.path, workspace="default")["broker:snaptrade"]
        self.assertEqual(len(outcome.needs), health.MAX_REASONS)

    def test_a_corrupt_file_reads_as_nothing_and_is_replaced(self) -> None:
        self.path.write_text("{not json")
        self.assertEqual(health.read(path=self.path, workspace="default"), {})

        health.record(path=self.path, workspace="default", step=PUSH_STEP, ok=True)
        self.assertIn(PUSH_STEP, health.read(path=self.path, workspace="default"))

    def test_a_malformed_entry_is_left_out_not_raised(self) -> None:
        self.path.write_text(
            json.dumps(
                {
                    "default": {
                        "a": {"ok": "yes", "at": NIGHT.isoformat()},
                        "b": {"ok": True, "at": "not a time"},
                        "c": "nonsense",
                        "d": {"ok": True, "at": "2026-12-19T23:30:00"},
                    }
                }
            )
        )

        self.assertEqual(list(health.read(path=self.path, workspace="default")), ["d"])

    def test_a_file_it_cannot_write_does_not_fail_the_step(self) -> None:
        # A step that worked must not become a failed run over a health file.
        blocked = Path(self.tmp.name) / "file"
        blocked.write_text("")

        health.record(path=blocked / "health.json", workspace="default", step="x", ok=1)

    def test_taken_returns_each_reason_once_and_forgets(self) -> None:
        health.need_person(reason="Sign in.")
        health.need_person(reason="Sign in.")

        self.assertEqual(health.taken(), ["Sign in."])
        self.assertEqual(health.taken(), [])


class EachPlaceThatKnowsSaysSo(UserConfigMixin, MemoryKeyringMixin, unittest.TestCase):
    def tearDown(self) -> None:
        health.taken()
        super().tearDown()

    def test_a_disabled_snaptrade_connection_needs_a_person(self) -> None:
        snaptrade_module.flag_disabled(
            skipped=[
                (
                    "Skipped Schwab / Brokerage: excluded, because another broker "
                    "covers it."
                )
            ]
        )
        self.assertEqual(health.taken(), [])

        snaptrade_module.flag_disabled(
            skipped=[
                (
                    f"Skipped Schwab / Brokerage: "
                    f"{snaptrade_module.CONNECTION_DISABLED} "
                    "2026-12-01, so the balance SnapTrade returns is the last one."
                )
            ]
        )
        (reason,) = health.taken()
        self.assertIn("snaptrade_register.py link", reason)
        # The banner never sees this, but the reason should not need to name the
        # account to be acted on either.
        self.assertNotIn("Brokerage", reason)

    def test_the_disabled_reason_still_carries_the_marker(self) -> None:
        # The constant and the sentence are one string now; this catches a
        # rewrite of the sentence that drops the marker the flag looks for.
        _, skipped = snaptrade_module.select_accounts(
            [{"id": "a1", "name": "Brokerage", "brokerage_authorization": "c1"}],
            {"c1": {"disabled": True, "disabled_date": "2026-12-01"}},
            now=NIGHT,
            max_age_days=3,
            include_liabilities=False,
            allow_stale=False,
            excluded=set(),
        )

        self.assertTrue(
            any(snaptrade_module.CONNECTION_DISABLED in r for r in skipped), skipped
        )

    def test_a_monarch_connection_to_reconnect_needs_a_person(self) -> None:
        _, skipped = monarch_module.select_accounts(
            ["Joint"],
            [{"id": "m1", "name": "Joint", "balance": 10.0}],
            {"m1": {"broken": True, "synced": None, "institution": "Ally"}},
            now=NIGHT,
            max_age_days=3,
            allow_stale=False,
        )
        monarch_module.flag_reconnects(skipped=skipped)

        (reason,) = health.taken()
        self.assertIn("reconnect", reason)

    def test_monarch_with_no_sign_in_needs_a_person(self) -> None:
        from stonksmith.brokers.monarch import broker as monarch

        conn = monarch.MonarchBroker.__new__(monarch.MonarchBroker)
        conn.args = MagicMock(sign_in=False)
        conn.logger = MagicMock()

        with patch.object(monarch.KeyringTokenStore, "load", return_value=None):
            self.assertFalse(conn.create_conn_obj())

        conn.http.close()
        (reason,) = health.taken()
        self.assertIn("--sign-in", reason)

    def test_a_refused_wealthfolio_token_needs_a_person(self) -> None:
        from stonksmith.etc.config import WealthfolioServer
        from stonksmith.etc.wealthfolio_push import run_push

        server = FakeWealthfolio(status=401)
        _, failed = run_push(
            export=exported(ROWS),
            mapping={LABEL: NAME},
            token=TOKEN,
            lock=Path("/nonexistent/mcp.lock"),
            server=WealthfolioServer(
                endpoint="https://wealthfolio.lab.example/mcp", ca_file=None
            ),
            http_factory=server.factory,
        )

        self.assertTrue(failed)
        (reason,) = health.taken()
        self.assertIn("refused the token", reason)
        self.assertNotIn(TOKEN, reason)

    def test_a_server_that_is_down_fails_without_asking_for_a_sign_in(self) -> None:
        # Down tonight, up tomorrow: a failure alert, not a sign-in alert.
        from stonksmith.etc.config import WealthfolioServer
        from stonksmith.etc.wealthfolio_push import run_push

        def down(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("Connection refused", request=request)

        _, failed = run_push(
            export=exported(ROWS),
            mapping={LABEL: NAME},
            token=TOKEN,
            lock=Path("/nonexistent/mcp.lock"),
            server=WealthfolioServer(
                endpoint="https://wealthfolio.lab.example/mcp", ca_file=None
            ),
            http_factory=lambda: httpx.Client(transport=httpx.MockTransport(down)),
        )

        self.assertTrue(failed)
        self.assertEqual(health.taken(), [])

    def test_a_broker_run_records_what_it_was_told(self) -> None:
        health.need_person(reason="Monarch needs a sign-in.")

        with patch("stonksmith.main.get_workspace", return_value="default"):
            record_health(broker_name="monarch", ok=False)

        outcome = health.read(path=etc_paths.health_path, workspace="default")[
            "broker:monarch"
        ]
        self.assertFalse(outcome.ok)
        self.assertEqual(outcome.needs, ("Monarch needs a sign-in.",))
        self.assertEqual(health.taken(), [])


class ThePushRecordsHowItWent(UserConfigMixin, MemoryKeyringMixin, unittest.TestCase):
    config_body = (
        "[WEALTHFOLIO]\nurl = https://wealthfolio.lab.example\n"
        "accounts =\n    Demo / Brokerage = Brokerage\n"
    )

    def test_a_push_with_no_token_is_recorded_as_needing_a_person(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            home = Path(name)
            seed_home(home=home, through=TODAY)
            workspaces = home / ".stonksmith" / "workspaces"
            write_history(workspace=workspaces / "default", through=TODAY)

            shell = StonkSmithDBMenu.__new__(StonkSmithDBMenu)
            shell.workspace = "default"
            shell.failed = False

            with (
                patch("stonksmith.etc.portfolio.workspace_dir", str(workspaces)),
                patch("stonksmith.etc.secrets.get_secret", return_value=None),
                patch("builtins.print"),
            ):
                shell.do_wealthfolio(f"--push {home / 'export'}")

        self.assertTrue(shell.failed)
        outcome = health.read(path=etc_paths.health_path, workspace="default")[
            PUSH_STEP
        ]
        self.assertFalse(outcome.ok)
        self.assertEqual(len(outcome.needs), 1)
        self.assertIn("token", outcome.needs[0])

    def test_an_export_without_push_records_nothing(self) -> None:
        # Only the push is a scheduled step worth watching; a hand-run export
        # must not clear a failure the push recorded.
        with tempfile.TemporaryDirectory() as name:
            home = Path(name)
            seed_home(home=home, through=TODAY)
            workspaces = home / ".stonksmith" / "workspaces"
            write_history(workspace=workspaces / "default", through=TODAY)

            shell = StonkSmithDBMenu.__new__(StonkSmithDBMenu)
            shell.workspace = "default"
            shell.failed = False

            with (
                patch("stonksmith.etc.portfolio.workspace_dir", str(workspaces)),
                patch("builtins.print"),
            ):
                shell.do_wealthfolio(str(home / "export"))

        self.assertFalse(etc_paths.health_path.exists())


class AlertsSayWhatNeedsDoing(unittest.TestCase):
    def raised(self, steps: dict[str, StepHealth], **settings: object) -> list:
        return alerts.evaluate(
            portfolio=empty(),
            settings=AlertSettings(**settings),  # type: ignore[arg-type]
            today=TODAY,
            steps=steps,
        )

    def test_a_failed_push_is_a_failure_alert(self) -> None:
        (alert,) = self.raised({PUSH_STEP: StepHealth(at=NIGHT, ok=False)})

        self.assertEqual(alert.kind, "failed")
        self.assertEqual(alert.key, f"failed:{PUSH_STEP}")
        self.assertEqual(alert.summary, "The Wealthfolio push failed")

    def test_a_step_that_worked_raises_nothing(self) -> None:
        self.assertEqual(self.raised({PUSH_STEP: StepHealth(at=NIGHT, ok=True)}), [])

    def test_a_needed_sign_in_is_said_once_and_not_as_a_failure(self) -> None:
        (alert,) = self.raised(
            {
                "broker:monarch": StepHealth(
                    at=NIGHT, ok=False, needs=("Monarch needs a sign-in.",)
                )
            }
        )

        self.assertEqual(alert.kind, "signin")
        self.assertEqual(alert.summary, "The monarch run needs a sign-in or reconnect")
        self.assertIn("Monarch needs a sign-in.", alert.detail)

    def test_a_sign_in_is_raised_even_when_the_run_exited_zero(self) -> None:
        # One SnapTrade connection disabled while another syncs: the run works,
        # and this is the only place the lapse shows before `stale` a week on.
        (alert,) = self.raised(
            {"broker:snaptrade": StepHealth(at=NIGHT, ok=True, needs=("Relink it.",))}
        )

        self.assertEqual(alert.kind, "signin")

    def test_the_banner_never_carries_the_reason(self) -> None:
        # Reasons can name an account; the summary is what a lock screen shows.
        (alert,) = self.raised(
            {
                "broker:monarch": StepHealth(
                    at=NIGHT, ok=True, needs=("Reconnect Beneficiary A 529.",)
                )
            },
            show_details=True,
        )

        self.assertNotIn("Beneficiary", alert.summary)
        self.assertIn("Beneficiary", alert.detail)

    def test_a_step_that_no_longer_runs_is_not_reported(self) -> None:
        long_ago = NIGHT - dt.timedelta(days=30)

        self.assertEqual(
            self.raised({PUSH_STEP: StepHealth(at=long_ago, ok=False)}), []
        )

    def test_runs_false_turns_the_rule_off(self) -> None:
        self.assertEqual(
            self.raised({PUSH_STEP: StepHealth(at=NIGHT, ok=False)}, runs=False), []
        )

    def test_sign_ins_come_before_failures(self) -> None:
        kinds = [
            alert.kind
            for alert in self.raised(
                {
                    "broker:schwab529plan": StepHealth(at=NIGHT, ok=False),
                    PUSH_STEP: StepHealth(at=NIGHT, ok=False, needs=("New token.",)),
                }
            )
        ]

        self.assertEqual(kinds, ["signin", "failed"])

    def test_runs_is_read_from_the_config(self) -> None:
        with (
            patch("stonksmith.etc.config.get_config") as config,
        ):
            import configparser

            parsed = configparser.ConfigParser()
            parsed.read_string("[ALERTS]\nruns = maybe\n")
            config.return_value = parsed
            settings, refused = get_alerts()

        self.assertTrue(settings.runs)
        self.assertTrue(any("runs" in line for line in refused))


class TheAlertsCommandReadsTheFile(UserConfigMixin, unittest.TestCase):
    def test_a_failed_push_posts_and_then_holds(self) -> None:
        health.record(
            path=etc_paths.health_path,
            workspace="default",
            step=PUSH_STEP,
            ok=False,
            now=dt.datetime.now(tz=dt.UTC),
        )

        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            (root / "default").mkdir()
            state = root / "alerts.json"

            def run() -> tuple[str, MagicMock]:
                shell = StonkSmithDBMenu.__new__(StonkSmithDBMenu)
                shell.workspace = "default"
                shell.failed = False
                printed: list[str] = []
                posting = MagicMock(return_value=None)

                with (
                    patch("stonksmith.etc.portfolio.workspace_dir", str(root)),
                    patch("stonksmith.etc.paths.alerts_path", state),
                    patch(
                        "stonksmith.etc.config.get_alerts",
                        return_value=(AlertSettings(), []),
                    ),
                    patch.object(alerts, "channel", return_value="/usr/bin/osascript"),
                    patch.object(alerts, "post", posting),
                    patch(
                        "builtins.print",
                        side_effect=lambda *a: printed.append(" ".join(map(str, a))),
                    ),
                ):
                    shell.do_alerts("")

                return "\n".join(printed), posting

            output, posting = run()
            self.assertIn("The Wealthfolio push failed", output)
            posting.assert_called_once()
            self.assertIn(
                "The Wealthfolio push failed", posting.call_args.kwargs["text"]
            )

            _, posting = run()
            posting.assert_not_called()


if __name__ == "__main__":
    unittest.main()
