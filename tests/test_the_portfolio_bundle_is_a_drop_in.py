# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""
The security write-ups convert into posts the portfolio will build and publish safely.

scripts/build_portfolio_bundle.py turns the threat model, the reports, the CTF
walkthroughs and the lab's detection write-up into blog posts for a separate
Astro site. Nothing in this repository renders them, so a conversion that is
wrong in a way the portfolio cares about is found there: its content schema
fails the build on a missing field or an over-long title, Astro renders raw
HTML as HTML, and its content guard fails the deploy on anything shaped like
an email address. Each of those is held here, before the copy:

- Every post has the front matter the schema demands, inside its limits, and
  ``draft: true``, so copying the bundle publishes nothing by itself.
- Every link from one post to another names a post in the bundle and, with a
  fragment, a heading in it; every GitHub link names a path that exists.
- Raw HTML and email- or phone-shaped strings are refused rather than written.
  The stored-XSS walkthrough quotes its payloads, and one quoted outside a code
  span would run on the portfolio.
- Every CTF walkthrough is in the bundle, so a sixth cannot be written and
  left off.
- A write-up the portfolio already has a post for is not converted, so the
  bundle cannot overwrite a live post; links to it go to that post.
"""

import importlib.util
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any

from package_tree import REPO

SCRIPTS: Path = REPO / "scripts"
GITHUB_BLOB: str = "https://github.com/Gerrrt/StonkSmith/blob/main/"
GITHUB_TREE: str = "https://github.com/Gerrrt/StonkSmith/tree/main/"
LINK = re.compile(r"\]\(([^)\s]+)")


def _load(name: str) -> Any:
    """Load a script by path, since scripts/ is not an importable package."""

    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


def front_matter(text: str) -> tuple[dict[str, str], str]:
    """
    Split a post into its front matter, as raw values, and its body.

    :param text: The post
    :return: Each key's raw value, and the markdown after the front matter
    :rtype: tuple[dict[str, str], str]
    """

    _, head, body = text.split("---\n", 2)
    fields: dict[str, str] = {}

    for line in head.splitlines():
        key, _, value = line.partition(": ")
        fields[key] = value

    return fields, body


def headings(markdown: str, slug: Any) -> set[str]:
    """
    The anchor of every heading in a document, outside fenced code.

    :param markdown: The document
    :param slug: The site builder's GitHub slug rule
    :return: Every heading's anchor
    :rtype: set[str]
    """

    found: set[str] = set()
    fenced: bool = False

    for line in markdown.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        elif not fenced and re.match(r"#{1,6} ", line):
            found.add(slug(line.lstrip("#").strip()))

    return found


class PortfolioBundle(unittest.TestCase):
    """The bundle as built, read the way the portfolio would."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.bundle = _load("build_portfolio_bundle")
        cls.slug = staticmethod(_load("build_site").slug)
        cls.workdir = tempfile.TemporaryDirectory()
        cls.out: Path = Path(cls.workdir.name) / "bundle"
        cls.written: list[Path] = cls.bundle.build(cls.out)
        cls.posts: dict[str, str] = {
            path.stem: path.read_text(encoding="utf-8")
            for path in cls.written
            if path.suffix == ".md" and path.name != "README.md"
        }

    @classmethod
    def tearDownClass(cls) -> None:
        cls.workdir.cleanup()

    def test_every_post_was_written_where_the_portfolio_reads_them(self) -> None:
        self.assertEqual(len(self.posts), len(self.bundle.POSTS))

        for path in self.written:
            if path.name != "README.md":
                with self.subTest(post=path.name):
                    self.assertEqual(path.parent, self.out / "src" / "content" / "blog")

    def test_front_matter_fits_the_portfolio_schema_and_is_a_draft(self) -> None:
        for name, text in self.posts.items():
            fields, body = front_matter(text)

            with self.subTest(post=name):
                self.assertEqual(
                    set(fields), {"title", "description", "date", "tags", "draft"}
                )
                self.assertLessEqual(len(fields["title"].strip('"')), 120)
                self.assertLessEqual(len(fields["description"].strip('"')), 300)
                self.assertRegex(fields["date"], r"^\d{4}-\d{2}-\d{2}$")
                self.assertRegex(fields["tags"], r'^\["[a-z-]+"(, "[a-z-]+")*\]$')
                self.assertEqual(fields["draft"], "true")
                # The layout renders the title; a second one in the body
                # would print it twice.
                self.assertNotRegex(body.lstrip(), r"^# ")

    def test_every_link_between_posts_lands_on_a_post_and_heading(self) -> None:
        checked: int = 0

        for name, text in self.posts.items():
            for target in LINK.findall(text):
                if not target.startswith("/blog/"):
                    continue

                post, _, fragment = target.removeprefix("/blog/").partition("#")
                checked += 1

                with self.subTest(post=name, target=target):
                    existing: set[str] = set(self.bundle.EXISTING.values())

                    if post in existing:
                        # A post already on the portfolio: its headings are not
                        # in hand to check, so a fragment into it is refused.
                        self.assertFalse(fragment, "no headings to check against")
                        continue

                    self.assertIn(post, self.posts)

                    if fragment:
                        self.assertIn(fragment, headings(self.posts[post], self.slug))

        self.assertGreater(checked, 0, "no links between posts found to check")

    def test_every_other_relative_link_was_sent_to_github(self) -> None:
        checked: int = 0

        for name, text in self.posts.items():
            for target in LINK.findall(text):
                if target.startswith(("/blog/", "#", "mailto:")):
                    continue

                blob: bool = target.startswith(GITHUB_BLOB)
                tree: bool = target.startswith(GITHUB_TREE)

                if target.startswith(("http://", "https://")) and not (blob or tree):
                    continue

                with self.subTest(post=name, target=target):
                    self.assertTrue(
                        blob or tree,
                        f"{target} is relative, and resolves to nothing on the "
                        "portfolio",
                    )
                    prefix: str = GITHUB_BLOB if blob else GITHUB_TREE
                    path: Path = REPO / target.removeprefix(prefix).partition("#")[0]
                    self.assertTrue(path.is_file() if blob else path.is_dir())
                    checked += 1

        self.assertGreater(checked, 0, "no GitHub links found to check")

    def test_a_write_up_the_portfolio_already_covers_links_to_its_post(self) -> None:
        sources: set[str] = {post.source for post in self.bundle.POSTS}
        self.assertTrue(self.bundle.EXISTING)

        for source, slug in self.bundle.EXISTING.items():
            with self.subTest(source=source):
                self.assertNotIn(source, sources, "converted twice")
                self.assertNotIn(slug, self.posts, "would overwrite the live post")
                for name, text in self.posts.items():
                    with self.subTest(post=name):
                        self.assertIn(f"](/blog/{slug})", text)

    def test_every_ctf_walkthrough_is_in_the_bundle(self) -> None:
        walkthroughs: list[Path] = sorted(
            (REPO / "docs" / "ctf-walkthroughs").glob("*.md")
        )
        self.assertGreater(len(walkthroughs), 1, "the walkthroughs have moved")

        sources: set[str] = {post.source for post in self.bundle.POSTS}

        for path in walkthroughs:
            with self.subTest(walkthrough=path.name):
                self.assertIn(path.relative_to(REPO).as_posix(), sources)

    def test_the_xss_payloads_stay_in_code(self) -> None:
        text: str = self.posts["stonksmith-ctf-stored-xss"]

        self.assertIn("onerror=alert(document.cookie)", text)

        # Every line that carries a payload is inside a fence or a code span.
        for line in text.splitlines():
            if "<img" in line:
                with self.subTest(line=line):
                    self.assertTrue(
                        line.startswith((" ", "\t")) or "`" in line,
                        "a payload outside code would render on the portfolio",
                    )

    def test_raw_html_is_refused(self) -> None:
        post = self.bundle.POSTS[0]

        with self.assertRaises(self.bundle.Refused):
            self.bundle.check(
                "An alias of <img src=x onerror=alert(1)> renders.\n", post
            )

        # The same payload in a code span is what the walkthroughs do.
        self.bundle.check("An alias of `<img src=x onerror=alert(1)>`.\n", post)

    def test_what_the_content_guard_refuses_is_refused_here(self) -> None:
        post = self.bundle.POSTS[0]

        for text in ("Write to someone@gmail.com.\n", "Call 555-867-5309.\n"):
            with self.subTest(text=text), self.assertRaises(self.bundle.Refused):
                self.bundle.check(text, post)

        self.bundle.check("Commits are signed as 1+x@users.noreply.github.com.\n", post)


if __name__ == "__main__":
    unittest.main()
