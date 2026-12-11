# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""The deliberately vulnerable lab never reaches a release or the real app.

lab/ holds a copy of StonkSmith with five bugs left in on purpose. It is safe
only while it stays a hand-run script in a clone. Two ways it could stop being
that, and neither would fail anything else in the suite:

* **The sdist.** hatchling's sdist takes every file git does not ignore, so
  without an exclude the lab would be uploaded to PyPI inside the source
  archive. The wheel is narrower (``packages`` names src/stonksmith alone), but
  that is a property of one setting, which is also checked here.
* **An import.** Anything under src/ that reached into lab/ would carry the
  bugs into the installed tool.

Verified by building: with the exclude removed, ``uv build`` puts
``stonksmith-<version>/lab/stonksmith_lab.py`` in the sdist; with it, the
archive has no lab/ entry.
"""

import ast
import tomllib
import unittest

from package_tree import PACKAGE, REPO

LAB = REPO / "lab"


def build_config() -> dict:
    with (REPO / "pyproject.toml").open(mode="rb") as f:
        return tomllib.load(f)["tool"]["hatch"]["build"]["targets"]


class TheReleaseLeavesTheLabOut(unittest.TestCase):
    def test_the_lab_is_where_this_test_looks(self) -> None:
        # Before the assertions below: if lab/ moved, an exclude for the old
        # path would keep passing while the new one shipped.
        self.assertTrue((LAB / "stonksmith_lab.py").is_file())

    def test_the_sdist_excludes_it(self) -> None:
        self.assertIn("/lab", build_config()["sdist"]["exclude"])

    def test_the_wheel_holds_only_the_package(self) -> None:
        self.assertEqual(build_config()["wheel"]["packages"], ["src/stonksmith"])

    def test_the_lab_is_not_a_package(self) -> None:
        self.assertFalse((LAB / "__init__.py").exists())


class NothingInTheAppReachesTheLab(unittest.TestCase):
    def test_no_module_imports_it(self) -> None:
        sources = sorted(PACKAGE.rglob("*.py"))
        self.assertTrue(sources)
        for source in sources:
            tree = ast.parse(source.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                names: list[str] = []
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    names = [node.module]
                for name in names:
                    with self.subTest(source=source.name, name=name):
                        self.assertNotIn("stonksmith_lab", name)
                        self.assertFalse(name.split(".")[0] == "lab")


if __name__ == "__main__":
    unittest.main()
