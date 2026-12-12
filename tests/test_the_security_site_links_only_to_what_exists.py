# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""
Every link on the published security site lands somewhere real.

scripts/build_security_site.py renders the security write-ups to GitHub Pages,
and rewrites their links on the way: a link to another page on the site becomes
that page's ``.html``, and a link to anything else -- a test, a source file, the
lab -- becomes the same file on GitHub. Get that wrong and the site still builds,
every page still renders, and the broken link is found by the reader it was
built for. tests/test_doc_cross_references.py checks the markdown; this checks
what the markdown turns into, which is a different set of addresses.

So the site is built into a temporary directory and every ``href`` and ``src``
on it is resolved: a relative one must name a file the build wrote, and its
fragment an ``id`` on that page; a GitHub one must name a path that exists in
this repository. Three more things are held while the site is in hand:

- Every CTF walkthrough is on it, so a sixth cannot be written and left off.
- Raw HTML in the markdown comes out as text. The stored-XSS walkthrough
  quotes its payloads, and with HTML passed through, one quoted in prose
  rather than in a code span would run on the page that explains it.
- The Pages workflow runs this builder, so the file tested is the file shipped.
"""

import importlib.util
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from package_tree import REPO

SCRIPT_FILE: Path = REPO / "scripts" / "build_security_site.py"
GITHUB_BLOB: str = "https://github.com/Gerrrt/StonkSmith/blob/main/"
GITHUB_TREE: str = "https://github.com/Gerrrt/StonkSmith/tree/main/"


def _load_script() -> Any:
    """Load the builder by path, since scripts/ is not an importable package."""

    spec = importlib.util.spec_from_file_location("build_security_site", SCRIPT_FILE)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


class Collector(HTMLParser):
    """Every link target and every element id on one page."""

    def __init__(self) -> None:
        super().__init__()
        self.targets: list[str] = []
        self.ids: set[str] = set()
        self.tags: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append(tag)

        for name, value in attrs:
            if name in {"href", "src"} and value is not None:
                self.targets.append(value)
            if name == "id" and value is not None:
                self.ids.add(value)


def collect(path: Path) -> Collector:
    """
    Parse one built page.

    :param path: The HTML file
    :return: Its links, ids and tags
    :rtype: Collector
    """

    collector = Collector()
    collector.feed(path.read_text(encoding="utf-8"))

    return collector


class SecuritySite(unittest.TestCase):
    """The site as built, read the way a browser would follow it."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.script = _load_script()
        cls.workdir = tempfile.TemporaryDirectory()
        cls.out: Path = Path(cls.workdir.name) / "_site"
        cls.written: list[Path] = cls.script.build(cls.out)
        cls.pages: dict[Path, Collector] = {
            path: collect(path) for path in cls.written if path.suffix == ".html"
        }

    @classmethod
    def tearDownClass(cls) -> None:
        cls.workdir.cleanup()

    def test_the_build_wrote_every_page(self) -> None:
        self.assertEqual(len(self.pages), len(self.script.PAGES))
        self.assertTrue((self.out / "index.html").is_file())

    def test_every_relative_link_lands_on_a_built_page_and_heading(self) -> None:
        checked: int = 0

        for page, found in self.pages.items():
            for target in found.targets:
                if target.startswith(("http://", "https://", "mailto:")):
                    continue

                relative, _, fragment = target.partition("#")
                destination: Path = (
                    (page.parent / relative).resolve() if relative else page
                )
                checked += 1

                with self.subTest(page=page.name, target=target):
                    self.assertTrue(
                        destination.is_relative_to(self.out.resolve()),
                        f"{target} leaves the site",
                    )
                    self.assertTrue(destination.is_file(), f"{target} was not built")

                    if fragment:
                        self.assertIn(fragment, collect(destination).ids)

        self.assertGreater(checked, 0, "no relative links found to check")

    def test_every_github_link_names_a_path_in_this_repository(self) -> None:
        checked: int = 0

        for page, found in self.pages.items():
            for target in found.targets:
                for prefix in (GITHUB_BLOB, GITHUB_TREE):
                    if not target.startswith(prefix):
                        continue

                    path: Path = REPO / target.removeprefix(prefix).partition("#")[0]
                    checked += 1

                    with self.subTest(page=page.name, target=target):
                        self.assertTrue(
                            path.is_file() if prefix == GITHUB_BLOB else path.is_dir(),
                            f"{target} names nothing in the repository",
                        )

        self.assertGreater(checked, 0, "no GitHub links found to check")

    def test_a_link_to_a_page_on_the_site_stays_on_the_site(self) -> None:
        by_target: dict[Path, str] = {
            self.out / page.target: page.source for page in self.script.PAGES
        }
        sources: set[str] = set(by_target.values())

        for page, found in self.pages.items():
            for target in found.targets:
                path: str = target.removeprefix(GITHUB_BLOB).partition("#")[0]

                if not target.startswith(GITHUB_BLOB) or path not in sources:
                    continue

                # The footer's link to the page's own source is meant to leave.
                with self.subTest(page=page.name, target=target):
                    self.assertEqual(
                        path,
                        by_target[page],
                        f"{target} is on the site, so the link should stay there",
                    )

    def test_every_ctf_walkthrough_is_published(self) -> None:
        walkthroughs: list[Path] = sorted(
            (REPO / "docs" / "ctf-walkthroughs").glob("*.md")
        )
        self.assertGreater(len(walkthroughs), 1, "the walkthroughs have moved")

        sources: set[str] = {page.source for page in self.script.PAGES}

        for path in walkthroughs:
            with self.subTest(walkthrough=path.name):
                self.assertIn(path.relative_to(REPO).as_posix(), sources)

    def test_the_xss_walkthroughs_payloads_render_as_text(self) -> None:
        page: Path = self.out / "ctf" / "04-xss.html"
        found: Collector = self.pages[page]
        text: str = page.read_text(encoding="utf-8").replace("&#39;", "'")

        self.assertIn("onerror=alert(document.cookie)", text)
        self.assertNotIn("img", found.tags)
        self.assertNotIn("script", found.tags)

    def test_raw_html_in_prose_is_escaped_not_rendered(self) -> None:
        # The walkthrough keeps its payloads in code spans today, so the page
        # above would pass with HTML passthrough on. This is the case it is
        # guarding: the same payload written as prose.
        prose: str = "An alias of <img src=x onerror=alert(1)> renders.\n"
        rendered: str = self.script.renderer().render(prose)

        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", rendered)
        self.assertNotIn("<img", rendered)

    def test_the_pages_workflow_runs_this_builder(self) -> None:
        workflow: str = (REPO / ".github" / "workflows" / "pages.yml").read_text(
            encoding="utf-8"
        )

        self.assertIn("scripts/build_security_site.py", workflow)


if __name__ == "__main__":
    unittest.main()
