# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""A broker that no longer ships says where its accounts went.

2.0 removed `ally`, as 1.0 removed `fidelity`. A crontab written before either
still says `stonksmith ally -M ally`, and argparse answers that with "invalid
choice: 'ally'" -- which reads like a typo, and says nothing about the account
now being read by `monarch` or about the `ally.db` that keeps being counted
until it is moved. The run fails either way; this pins that it fails saying why.

Two things it must not do. It must not change the exit status, because a
wrapper keyed on argparse's 2 would read anything else as a different kind of
failure. And it must not shadow a broker of the operator's own that happens to
use a retired name: that one is discovered, registers a subparser, and runs.
"""

import io
import sys
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

from stonksmith.etc.cli import RETIRED_BROKERS, gen_cli_args, retired_broker
from stonksmith.loaders.brokerloader import BrokerLoader

REPO = Path(__file__).resolve().parents[1]


class _RepoOnlyLoader(BrokerLoader):
    """A loader that ignores ~/.stonksmith/brokers; see test_cli_flag_placement."""

    def __init__(self) -> None:
        super().__init__()
        self.stonksmith_path = REPO / "absent"


def _run(*argv: str) -> tuple[int, str]:
    stderr = io.StringIO()

    with (
        patch.object(sys, "argv", ["stonksmith", *argv]),
        patch("stonksmith.etc.cli.BrokerLoader", _RepoOnlyLoader),
        redirect_stderr(stderr),
    ):
        try:
            gen_cli_args()

        except SystemExit as exited:
            return int(str(exited.code)), stderr.getvalue()

    raise AssertionError(f"{argv} parsed; it should have been refused")


class RetiredBrokerTests(unittest.TestCase):
    def test_ally_names_its_replacement(self) -> None:
        code, said = _run("ally", "-M", "ally")

        self.assertEqual(code, 2)
        self.assertIn("removed in 2.0", said)
        self.assertIn("monarch", said)
        self.assertIn("ally.db", said)
        self.assertNotIn("invalid choice", said)

    def test_a_flag_before_the_name_does_not_hide_it(self) -> None:
        code, said = _run("--verbose", "ally", "-M", "ally", "--manual-login")

        self.assertEqual(code, 2)
        self.assertIn("removed in 2.0", said)

    def test_fidelity_is_named_too(self) -> None:
        _, said = _run("fidelity", "-M", "fidelity")

        self.assertIn("removed in 1.0", said)
        self.assertIn("snaptrade broker", said)

    def test_an_unknown_name_is_still_an_ordinary_usage_error(self) -> None:
        code, said = _run("allly")

        self.assertEqual(code, 2)
        self.assertIn("invalid choice", said)

    def test_a_shipped_broker_is_never_mistaken_for_one(self) -> None:
        self.assertFalse(
            {"manual", "monarch", "schwab529plan", "snaptrade", "tsp"}
            & set(RETIRED_BROKERS)
        )

    def test_a_broker_of_your_own_with_the_name_wins(self) -> None:
        # Discovered under ~/.stonksmith/brokers, registered, and so available:
        # the notice stays out of its way.
        self.assertIsNone(retired_broker(argv=["ally"], available={"ally"}))

    def test_no_broker_at_all_is_not_a_retired_one(self) -> None:
        self.assertIsNone(retired_broker(argv=["--version"], available=set()))


if __name__ == "__main__":
    unittest.main()
