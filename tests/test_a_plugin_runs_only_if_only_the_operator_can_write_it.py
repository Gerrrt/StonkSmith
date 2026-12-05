# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""A plugin under ~/.stonksmith runs only if nobody else could have written it.

Both loaders execute every ``.py`` they find under ``~/.stonksmith/brokers`` and
``~/.stonksmith/modules`` -- the module loader on any listing, to read each
module's name. The threat model leans on the directories being 0700 for this,
and SECURITY.md says plainly that the modes are best-effort: on a filesystem
without POSIX modes, or for a file copied in from somewhere looser, the chmod
can quietly not happen, and nothing checked again before running the code.

That is the gap OpenSSH closes with ``StrictModes`` and Python's own ``pip``
closes for its cache: before running or trusting a file, refuse it if anyone
but its owner could have changed it. The loaders now do the same -- a plugin
that is group- or world-writable, sits in a directory that is, or is owned by
someone else is skipped with a message naming why, and **is never executed**.
That last part is what the tests check: each plugin touches a sentinel on
import, so "skipped" cannot be satisfied by executing it and discarding the
result.

Found in the review in docs/pentest-report.md (SS-06).
"""

import os
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

from stonksmith.etc.logger import stonksmith_logger
from stonksmith.etc.permissions import unsafe_to_run
from stonksmith.loaders import moduleloader
from stonksmith.loaders.brokerloader import BrokerLoader
from stonksmith.loaders.moduleloader import ModuleLoader

POSIX = hasattr(os, "getuid")

MODULE = """
from pathlib import Path
Path({sentinel!r}).touch()

class Probe:
    name = "probe"
    description = "d"
    supported_brokers = ["x"]
    options = {{}}

    def on_login(self, context):
        return None
"""


class _StubDB:
    pass


@unittest.skipUnless(POSIX, "file ownership and modes are POSIX")
class UnsafeToRunTests(unittest.TestCase):
    """The check itself."""

    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.root.chmod(0o700)
        self.file = self.root / "plugin.py"
        self.file.write_text("")
        self.file.chmod(0o600)

    def test_an_owner_only_file_is_safe(self) -> None:
        self.assertIsNone(unsafe_to_run(path=self.file))

    def test_a_group_or_world_writable_file_is_not(self) -> None:
        for mode in (0o620, 0o602, 0o666):
            with self.subTest(mode=oct(mode)):
                self.file.chmod(mode)
                self.assertIn("writable", unsafe_to_run(path=self.file) or "")

    def test_a_writable_directory_is_not(self) -> None:
        self.root.chmod(0o777)
        self.addCleanup(self.root.chmod, 0o700)
        self.assertIn("writable", unsafe_to_run(path=self.file) or "")

    def test_a_file_owned_by_someone_else_is_not(self) -> None:
        with patch.object(os, "getuid", return_value=os.getuid() + 1):
            self.assertIn("owned", unsafe_to_run(path=self.file) or "")

    def test_a_writable_ancestor_inside_the_boundary_is_not(self) -> None:
        # Whoever can write brokers/ can rename probe/ away and put their own
        # in its place between the check and the import.
        middle = self.root / "brokers"
        nested = middle / "probe"
        nested.mkdir(parents=True, mode=0o700)
        plugin = nested / "broker.py"
        plugin.write_text("")
        plugin.chmod(0o600)

        self.assertIsNone(unsafe_to_run(path=plugin, boundary=self.root))

        middle.chmod(0o777)
        self.addCleanup(middle.chmod, 0o700)
        self.assertIn(str(middle), unsafe_to_run(path=plugin, boundary=self.root) or "")

    def test_a_symlink_is_judged_by_where_it_points(self) -> None:
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir(mode=0o700)
        target = elsewhere / "real.py"
        target.write_text("")
        target.chmod(0o600)
        link = self.root / "linked.py"
        link.symlink_to(target)

        self.assertIsNone(unsafe_to_run(path=link))

        elsewhere.chmod(0o777)
        self.addCleanup(elsewhere.chmod, 0o700)
        self.assertIn(str(elsewhere), unsafe_to_run(path=link) or "")

    def test_a_symlink_out_of_the_boundary_is_not(self) -> None:
        # Outside the trusted root there is no chain to check up to: a
        # world-writable directory anywhere above the target lets someone
        # replace it between the check and the import.
        inside = self.root / "home"
        inside.mkdir(mode=0o700)
        outside = self.root / "shared" / "slot"
        outside.mkdir(parents=True, mode=0o700)
        target = outside / "probe.py"
        target.write_text("")
        target.chmod(0o600)
        link = inside / "probe.py"
        link.symlink_to(target)

        self.assertIn("outside", unsafe_to_run(path=link, boundary=inside) or "")

    def test_a_symlink_within_the_boundary_is_checked_along_its_target(self) -> None:
        shared = self.root / "shared"
        slot = shared / "slot"
        slot.mkdir(parents=True, mode=0o700)
        target = slot / "probe.py"
        target.write_text("")
        target.chmod(0o600)
        link = self.root / "probe.py"
        link.symlink_to(target)

        self.assertIsNone(unsafe_to_run(path=link, boundary=self.root))

        shared.chmod(0o777)
        self.addCleanup(shared.chmod, 0o700)
        self.assertIn(str(shared), unsafe_to_run(path=link, boundary=self.root) or "")

    def test_a_writable_bytecode_cache_is_not(self) -> None:
        # importlib runs a matching .pyc in place of the source, so a cache
        # someone else can write is the same as a plugin they can write.
        cache = self.root / "__pycache__"
        cache.mkdir(mode=0o700)
        compiled = cache / "plugin.cpython-314.pyc"
        compiled.write_bytes(b"")
        compiled.chmod(0o600)

        self.assertIsNone(unsafe_to_run(path=self.file))

        compiled.chmod(0o666)
        self.assertIn(str(compiled), unsafe_to_run(path=self.file) or "")

        compiled.chmod(0o600)
        cache.chmod(0o777)
        self.addCleanup(cache.chmod, 0o700)
        self.assertIn(str(cache), unsafe_to_run(path=self.file) or "")


@unittest.skipUnless(POSIX, "file ownership and modes are POSIX")
class LoaderTests(unittest.TestCase):
    """Neither loader executes a plugin the check refuses."""

    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.home = Path(scratch.name)
        self.home.chmod(0o700)
        self.sentinel = self.home / "ran"

    def plugin(self, where: Path, mode: int) -> Path:
        where.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        where.write_text(MODULE.format(sentinel=str(self.sentinel)))
        where.chmod(mode)
        return where

    def test_a_writable_broker_is_not_discovered(self) -> None:
        self.plugin(self.home / "brokers" / "probe" / "broker.py", 0o666)
        loader = BrokerLoader()
        loader.stonksmith_path = self.home

        self.assertNotIn("probe", loader.get_brokers())

    def test_a_broker_under_a_writable_brokers_directory_is_not(self) -> None:
        self.plugin(self.home / "brokers" / "probe" / "broker.py", 0o600)
        (self.home / "brokers").chmod(0o777)
        self.addCleanup((self.home / "brokers").chmod, 0o700)
        loader = BrokerLoader()
        loader.stonksmith_path = self.home

        self.assertNotIn("probe", loader.get_brokers())

    def test_an_owner_only_broker_still_is(self) -> None:
        self.plugin(self.home / "brokers" / "probe" / "broker.py", 0o600)
        loader = BrokerLoader()
        loader.stonksmith_path = self.home

        self.assertIn("probe", loader.get_brokers())

    def modules(self) -> dict:
        loader = ModuleLoader(
            args=Namespace(broker="x", module=[]),
            db=_StubDB(),  # ty: ignore[invalid-argument-type]
            logger=stonksmith_logger,
        )
        with patch.object(moduleloader, "stonksmith_path", self.home):
            return loader.list_modules() or {}

    def test_a_writable_module_is_never_executed(self) -> None:
        self.plugin(self.home / "modules" / "probe.py", 0o666)
        self.addCleanup(sys.modules.pop, "StonkSmithModule", None)

        self.assertNotIn("probe", self.modules())
        self.assertFalse(self.sentinel.exists())

    def test_an_owner_only_module_still_runs(self) -> None:
        self.plugin(self.home / "modules" / "probe.py", 0o600)
        self.addCleanup(sys.modules.pop, "StonkSmithModule", None)

        self.assertIn("probe", self.modules())
        self.assertTrue(self.sentinel.exists())


if __name__ == "__main__":
    unittest.main()
