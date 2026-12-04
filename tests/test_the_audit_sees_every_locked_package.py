"""The dependency audit checks every version uv.lock pins, on every platform.

CI first audited `uv export` output. The export keeps each package's environment
marker, and pip-audit skips a requirement whose marker does not match the
machine it runs on -- so on the Ubuntu runner the Windows-only packages were
locked, exported and never audited: 86 of 88 checked, with nothing to say two
were missing. An advisory against either would have passed the gate.

scripts/locked_requirements.py reads the lock instead and drops the markers.
These cases pin that it lists every registry package, that the ones carrying a
platform marker are among them, and that CI uses it rather than the export.
"""

import importlib.util
import tomllib
import unittest
from pathlib import Path
from types import ModuleType

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "scripts" / "locked_requirements.py"
LOCK = REPO / "uv.lock"
CI = REPO / ".github" / "workflows" / "ci.yml"


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("locked_requirements", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class EveryLockedPackageIsListed(unittest.TestCase):
    def setUp(self) -> None:
        with LOCK.open("rb") as f:
            self.packages: list[dict] = tomllib.load(f)["package"]

        self.listed: list[str] = _script().locked(lock=LOCK)

    def test_every_registry_package_is_pinned(self) -> None:
        wanted = sorted(
            f"{p['name']}=={p['version']}"
            for p in self.packages
            if "registry" in p.get("source", {})
        )

        # Not empty before equal: two empty lists are equal, and a lock that
        # stopped parsing would otherwise pass this.
        self.assertTrue(wanted)
        self.assertEqual(self.listed, wanted)

    def test_platform_only_packages_are_included(self) -> None:
        # The ones the export path silently skipped. Found from the lock's own
        # markers, so the test still means something when the set changes.
        marked: set[str] = set()

        for package in self.packages:
            for dependency in package.get("dependencies", []):
                if "sys_platform" in dependency.get("marker", ""):
                    marked.add(dependency["name"])

        self.assertTrue(marked, "no platform-marked dependency in the lock")

        names = {line.split("==")[0] for line in self.listed}
        self.assertLessEqual(marked, names)

    def test_the_project_itself_is_left_out(self) -> None:
        self.assertNotIn("stonksmith", {line.split("==")[0] for line in self.listed})


class CiAuditsTheLockNotTheExport(unittest.TestCase):
    def test_ci_uses_the_script(self) -> None:
        # The commands only: the comment above the step names `uv export` to
        # say why it is not used.
        commands = "\n".join(
            line
            for line in CI.read_text().splitlines()
            if not line.lstrip().startswith("#")
        )

        self.assertIn("scripts/locked_requirements.py", commands)
        self.assertNotIn("uv export", commands)


if __name__ == "__main__":
    unittest.main()
