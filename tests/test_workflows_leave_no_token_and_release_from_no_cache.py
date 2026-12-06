# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""
No workflow leaves its token on disk, and the release builds from no cache.

Pentest finding I-03 (docs/pentest-report.md). Two refinements to workflows
that were otherwise in good shape:

- ``actions/checkout`` writes the job token into ``.git/config`` unless told
  not to, and it stays there for every later step. In CI those steps are
  ``uv sync`` and the test suite, which run code from every dependency. The
  token is ``contents: read``, so the exposure was small, but no step after
  the checkout talks to GitHub, so there was nothing to trade it for.
- The release build restored setup-uv's cache. A cache can be written by a
  different workflow run than the one that restores it, which makes it a
  known poisoning route into the one job whose output goes to PyPI. The
  workflow said ``enable-cache: true``, which overrode setup-uv's ``auto``
  (off for tag pushes). The test requires an explicit ``false`` rather than
  the option's absence, so a change of default in a dependabot bump cannot
  turn it back on.

Every workflow is read, not a list of them, so a new workflow is held to the
same rule without anyone remembering to add it here. The glob is checked to
find something, so a moved directory cannot make this pass by reading nothing.
"""

import unittest
from pathlib import Path

import yaml

from package_tree import REPO

WORKFLOWS: Path = REPO / ".github" / "workflows"


def steps_using(workflow: dict, action: str) -> list[dict]:
    """
    Every step in a workflow that uses the named action, at any version.

    :param workflow: The parsed workflow
    :param action: The action without its ref, like ``actions/checkout``
    :return: The matching steps
    :rtype: list[dict]
    """

    return [
        step
        for job in workflow["jobs"].values()
        for step in job.get("steps", [])
        if str(step.get("uses", "")).split("@")[0] == action
    ]


class Workflows(unittest.TestCase):
    """The two refinements, held across every workflow in the repository."""

    def setUp(self) -> None:
        self.workflows: dict[str, dict] = {
            path.name: yaml.safe_load(path.read_text())
            for path in sorted(WORKFLOWS.glob("*.yml"))
        }

        self.assertIn("ci.yml", self.workflows)
        self.assertIn("release.yml", self.workflows)

    def test_no_checkout_leaves_its_token_in_git_config(self) -> None:
        checkouts: int = 0

        for name, workflow in self.workflows.items():
            for step in steps_using(workflow, "actions/checkout"):
                checkouts += 1
                with self.subTest(workflow=name):
                    self.assertIs(
                        step.get("with", {}).get("persist-credentials"), False
                    )

        self.assertGreater(checkouts, 0, "no checkout steps found to check")

    def test_the_release_build_turns_the_cache_off_explicitly(self) -> None:
        setups: list[dict] = steps_using(
            self.workflows["release.yml"], "astral-sh/setup-uv"
        )

        self.assertTrue(setups, "the release no longer installs uv this way")

        for step in setups:
            self.assertIs(step.get("with", {}).get("enable-cache"), False)


if __name__ == "__main__":
    unittest.main()
