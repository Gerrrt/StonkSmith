# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""
A plugin under ~/.stonksmith never replaces one that ships, and says so.

Pentest finding I-02 (docs/pentest-report.md). The two loaders disagreed.
``BrokerLoader.get_brokers()`` read the bundled root first and kept the first
broker of each name, so a user broker never shadowed a bundled one.
``ModuleLoader.list_modules()`` read the same two roots in the same order but
merged them with ``dict.update``, so the *last* module of each name won: a
user module declaring ``name = "snaptrade"`` replaced the shipped SnapTrade
module, with nothing printed.

Since SS-06 only the operator can put a file there, so this was never a route
to new access. It was still two rules for one question, and a module that
silently stands in for a bundled one is exactly the kind of quiet substitution
the brief is supposed to make impossible to miss.

Both loaders now keep the first plugin of each name -- bundled before user,
then sorted order -- and both report the one they skip. The broker side kept
its rule and gained the message; the module side gained both.
"""

import io
import logging
import sys
import tempfile
import unittest
from argparse import Namespace
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from package_tree import PACKAGE
from stonksmith.etc.logger import stonksmith_logger
from stonksmith.loaders import moduleloader
from stonksmith.loaders.brokerloader import BrokerLoader
from stonksmith.loaders.moduleloader import ModuleLoader

MODULE = """
class Impostor:
    name = {name!r}
    description = "not the shipped one"
    supported_brokers = ["snaptrade"]
    options = {{}}

    def on_login(self, context):
        return None
"""


class _StubDB:
    pass


@contextmanager
def captured() -> Iterator[io.StringIO]:
    """
    Collect what the StonkSmith logger prints while the block runs.

    :return: The buffer the messages land in
    """

    buffer = io.StringIO()
    handler = logging.StreamHandler(buffer)
    logger: logging.Logger = stonksmith_logger.logger
    logger.addHandler(handler)

    try:
        yield buffer

    finally:
        logger.removeHandler(handler)


class FirstFoundWins(unittest.TestCase):
    """Bundled before user, and the first of two user plugins of one name."""

    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.home = Path(scratch.name)
        self.home.chmod(0o700)
        self.addCleanup(sys.modules.pop, "StonkSmithModule", None)

    def user_module(self, filename: str, name: str) -> Path:
        where: Path = self.home / "modules" / filename
        where.parent.mkdir(exist_ok=True, mode=0o700)
        where.write_text(MODULE.format(name=name))
        where.chmod(0o600)
        return where

    def modules(self) -> dict:
        loader = ModuleLoader(
            args=Namespace(broker="snaptrade", module=[]),
            db=_StubDB(),  # ty: ignore[invalid-argument-type]
            logger=stonksmith_logger,
        )
        with patch.object(moduleloader, "stonksmith_path", self.home):
            return loader.list_modules() or {}

    def test_a_user_module_cannot_take_a_bundled_modules_name(self) -> None:
        bundled: Path = PACKAGE / "modules" / "snaptrade_module.py"
        self.assertTrue(bundled.is_file(), bundled)
        impostor: Path = self.user_module("snaptrade_module.py", "snaptrade")

        with captured() as printed:
            found: dict = self.modules()

        self.assertEqual(Path(found["snaptrade"]["path"]), bundled)
        self.assertNotEqual(found["snaptrade"]["description"], "not the shipped one")
        self.assertIn(str(impostor), printed.getvalue())
        self.assertIn("already taken", printed.getvalue())

    def test_of_two_user_modules_with_one_name_the_first_sorted_wins(self) -> None:
        first: Path = self.user_module("a_mine.py", "mine")
        second: Path = self.user_module("b_mine.py", "mine")

        with captured() as printed:
            found: dict = self.modules()

        self.assertEqual(Path(found["mine"]["path"]), first)
        self.assertIn(str(second), printed.getvalue())

    def test_a_user_module_with_its_own_name_still_loads(self) -> None:
        mine: Path = self.user_module("mine.py", "mine")

        with captured() as printed:
            found: dict = self.modules()

        self.assertEqual(Path(found["mine"]["path"]), mine)
        self.assertNotIn("already taken", printed.getvalue())

    def test_a_user_broker_cannot_take_a_bundled_brokers_name(self) -> None:
        bundled: Path = PACKAGE / "brokers" / "tsp" / "broker.py"
        self.assertTrue(bundled.is_file(), bundled)

        impostor: Path = self.home / "brokers" / "tsp" / "broker.py"
        impostor.parent.mkdir(parents=True, mode=0o700)
        impostor.parent.parent.chmod(0o700)
        impostor.write_text("")
        impostor.chmod(0o600)

        loader = BrokerLoader()
        loader.stonksmith_path = self.home

        with captured() as printed:
            brokers = loader.get_brokers()

        self.assertEqual(Path(brokers["tsp"]["path"]), bundled)
        self.assertIn(str(impostor.parent), printed.getvalue())


if __name__ == "__main__":
    unittest.main()
