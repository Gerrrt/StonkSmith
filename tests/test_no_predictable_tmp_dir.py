# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""Every directory StonkSmith manages lives under the operator's own home.

There used to be one that did not: /tmp/stonksmith_hosted, a fixed name in a
world-writable directory, created on every run and written to by nothing. A
predictable name under /tmp belongs to whoever creates it first (CWE-379). On a
shared machine another user could make it before StonkSmith did, and then
mkdir(exist_ok=True) accepted their directory without a word while
restrict_dir()'s chmod failed quietly against it -- the modes are best-effort by
design, so nothing was reported. Pre-created as a symlink instead, the chmod
followed it and changed the mode of whatever it pointed at, which is something
of the operator's own.

It was invisible because it never failed. The directory was created, chmodded
and ignored, and tests/test_setup_tool_permissions.py checked its mode on a
stand-in path under a private temp directory, where nobody else can get there
first.
"""

import unittest
from pathlib import Path

from stonksmith.etc import paths


class NoManagedDirectoryLeavesTheHomeDirectory(unittest.TestCase):
    def test_the_list_is_not_empty(self) -> None:
        # Before the assertion over it: a loop over an empty tuple passes, and
        # that is how a test like this ends up asserting nothing.
        self.assertIn(paths.stonksmith_path, paths.managed_dirs)

    def test_each_one_is_under_home(self) -> None:
        home: Path = paths.home_path.resolve()

        for directory in paths.managed_dirs:
            with self.subTest(directory=str(directory)):
                self.assertTrue(
                    directory.resolve().is_relative_to(home),
                    f"{directory} is outside {home}, where a name StonkSmith "
                    "picks in advance can be claimed by another local user first",
                )

    def test_nothing_names_a_fixed_path_under_tmp(self) -> None:
        # Paths under home are exempt, because home itself may be under /tmp:
        # tests/test_suite_does_not_touch_home.py reruns this file with $HOME
        # pointed at a throwaway directory there. What is caught is a path that
        # is under /tmp on its own account, the way the old one was.
        #
        # Paths inside the installed package are exempt too: they are wherever
        # the checkout or virtualenv happens to be, which may well be /tmp, and
        # StonkSmith only reads from them.
        tmp: Path = Path("/tmp").resolve()
        exempt: tuple[Path, ...] = (
            paths.home_path.resolve(),
            paths.package_root.resolve(),
        )

        for name, value in vars(paths).items():
            if isinstance(value, Path) and not any(
                value.resolve().is_relative_to(root) for root in exempt
            ):
                with self.subTest(name=name):
                    self.assertFalse(
                        value.resolve().is_relative_to(tmp),
                        f"etc.paths.{name} is under /tmp",
                    )


if __name__ == "__main__":
    unittest.main()
