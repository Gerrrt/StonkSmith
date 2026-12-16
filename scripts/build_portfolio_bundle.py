"""Write the security write-ups as blog posts for the author's portfolio site.

The user guide on GitHub Pages is for someone who wants to run StonkSmith. The
threat model, the two assessment reports, the CTF walkthroughs and the lab's
detection write-up are for someone deciding whether to hire the
person who wrote it, and they belong where that reader already is: the
portfolio, an Astro site whose posts are markdown files in
``src/content/blog/``. This writes them in that shape.

    uv run python scripts/build_portfolio_bundle.py ~/portfolio-bundle

The output mirrors the portfolio's tree, so it copies straight in:

    cp -R ~/portfolio-bundle/src/content/blog/. ~/portfolio/src/content/blog/

Nothing here edits the portfolio, and nothing is committed: the markdown in
this repository stays the source, and the bundle is rebuilt from it whenever a
report changes. What the conversion has to get right, and which tests/
test_the_portfolio_bundle_is_a_drop_in.py holds:

- **Front matter the portfolio accepts.** Its content schema requires a title
  of at most 120 characters, a description of at most 300 and a date, and
  fails the build on anything else. Every post is written with
  ``draft: true``, so it is published by a deliberate edit and not by a copy.
- **Links.** A link to another write-up in the bundle becomes that post's
  ``/blog/`` address, fragment and all -- Astro slugs headings the way GitHub
  does. A link to anything else becomes the same file on GitHub.
- **No raw HTML.** Astro renders HTML in markdown as HTML. The stored-XSS
  walkthrough quotes its payloads; one quoted outside a code span would run on
  the portfolio. A post with any is refused rather than written.
- **Nothing the portfolio's content guard refuses.** Its guard fails a deploy
  on anything shaped like an email address or a phone number, so the same
  shapes are refused here, before the copy.
"""

import argparse
import datetime as dt
import posixpath
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from markdown_it import MarkdownIt

REPO = Path(__file__).resolve().parent.parent

#: Where a link to a file that is not in the bundle goes instead.
GITHUB = "https://github.com/Gerrrt/StonkSmith"
BRANCH = "main"

#: Where the posts go, relative to the portfolio's root.
BLOG = Path("src") / "content" / "blog"

#: The portfolio's schema limits, from its src/content.config.ts.
TITLE_MAX = 120
DESCRIPTION_MAX = 300


@dataclass(frozen=True)
class Post:
    """One write-up in this repository and the post it becomes."""

    source: str
    slug: str
    description: str
    tags: tuple[str, ...]


#: Every post in the bundle, in reading order.
POSTS: tuple[Post, ...] = (
    Post(
        "docs/threat-model.md",
        "stonksmith-threat-model",
        "Assets, adversaries, trust boundaries, STRIDE by component, attack "
        "trees and a scored risk register for a self-hosted finance tool.",
        ("threat-modeling", "appsec", "stonksmith"),
    ),
    Post(
        "docs/pentest-report.md",
        "stonksmith-pentest-report",
        "A white-box application assessment written up as a client report: "
        "scope, method, six findings with severity, the fix for each and the "
        "retest.",
        ("pentest", "appsec", "reporting", "stonksmith"),
    ),
    Post(
        "docs/fuzzing-and-sast.md",
        "stonksmith-fuzzing-and-sast",
        "Coverage-guided fuzzing with Atheris, Bandit and Semgrep triage, and "
        "project rules written from the fuzzer's crashes: nine more findings, "
        "all fixed.",
        ("fuzzing", "sast", "appsec", "stonksmith"),
    ),
    Post(
        "docs/ctf-walkthroughs/README.md",
        "stonksmith-ctf",
        "Five bugs put back into a copy of my own finance app, one per class "
        "it defends against, and how each one falls, gets fixed and gets "
        "proved.",
        ("ctf", "appsec", "web-security", "stonksmith"),
    ),
    Post(
        "docs/ctf-walkthroughs/01-vault-search-sqli.md",
        "stonksmith-ctf-sqli",
        "SQL injection in a search box: one quote to find it, a UNION to read "
        "every table, and the parameterised query that ends it.",
        ("ctf", "sqli", "web-security", "stonksmith"),
    ),
    Post(
        "docs/ctf-walkthroughs/02-audit-trail-csv-injection.md",
        "stonksmith-ctf-csv-injection",
        "CSV formula injection: a bug that never touches the server that has "
        "it, and attacks whoever opens the export instead.",
        ("ctf", "web-security", "stonksmith"),
    ),
    Post(
        "docs/ctf-walkthroughs/03-report-card-path-traversal.md",
        "stonksmith-ctf-path-traversal",
        "Path traversal past a check that was there all along, pointed at the "
        "wrong folder.",
        ("ctf", "web-security", "stonksmith"),
    ),
    Post(
        "docs/ctf-walkthroughs/04-alias-attack-stored-xss.md",
        "stonksmith-ctf-stored-xss",
        "Stored XSS through an account nickname, used to steal the session of "
        "the admin who reviews it.",
        ("ctf", "xss", "web-security", "stonksmith"),
    ),
    Post(
        "docs/ctf-walkthroughs/05-neighbours-ledger-idor.md",
        "stonksmith-ctf-idor",
        "An insecure direct object reference where the whole exploit is "
        "counting, and the ownership check that should have been there.",
        ("ctf", "idor", "web-security", "stonksmith"),
    ),
    Post(
        "lab/blue-team/README.md",
        "stonksmith-lab-detection",
        "The blue team's side of the CTF lab: what each exploit leaves in the "
        "log, the rules that alert on attempt and on success, and what they "
        "miss.",
        ("detection-engineering", "sigma", "purple-team", "stonksmith"),
    ),
)

#: Write-ups the portfolio already covers with a post of its own, and that
#: post's slug. They are not converted; a link to one goes to the post instead.
#: The case study is the long form of "Pentesting my own finance app", which
#: has been live since 2026-12-09 in the author's own voice, and its address
#: may already be shared -- a second post telling the same story would split
#: the readers between them.
EXISTING: dict[str, str] = {
    "docs/security-case-study.md": "pentesting-my-own-finance-app",
}

#: The line every post opens with, so a reader who lands on one deep page
#: from a search can find the overview the series hangs off.
SERIES = (
    "*Part of the StonkSmith security write-ups. "
    "[Pentesting my own finance app](/blog/{overview}) is the overview.*\n"
)

#: The shapes the portfolio's content guard (scripts/lib/rules.mjs) refuses
#: anywhere it publishes. Matched here so a post fails before it is copied
#: rather than when Cloudflare builds it.
REFUSED: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("phone number", re.compile(r"\b\(?\d{3}\)?[\s.\-]\d{3}[\s.\-]\d{4}\b")),
    (
        "email address",
        re.compile(r"[a-z0-9._%+\-]+@[a-z0-9.\-]+\.[a-z]{2,}", re.IGNORECASE),
    ),
)

#: An email-shaped string the guard allows, because it is not a mailbox.
ALLOWED_ADDRESSES = re.compile(
    r"example\.(?:com|org)|users\.noreply\.github\.com|^noreply@", re.IGNORECASE
)

#: An inline link or image target, and a reference-style definition.
INLINE_LINK = re.compile(r"(\]\()([^)\s]+)((?:\s+\"[^\"]*\")?\))")
REFERENCE = re.compile(r"^(\s*\[[^\]]+\]:\s*)(\S+)", re.MULTILINE)

SCHEMES = ("http://", "https://", "mailto:")


class Refused(ValueError):
    """A post that the portfolio would render unsafely or refuse to deploy."""


def rewrite(href: str, post: Post, slugs: dict[str, str]) -> str:
    """
    Point a link written for GitHub at the right place from the portfolio.

    :param href: The link target as written in the markdown
    :param post: The post the link sits in
    :param slugs: Every post in the bundle, by its source path
    :return: The target to write
    :rtype: str
    """

    if href.startswith(SCHEMES) or href.startswith("#"):
        return href

    path, _, fragment = href.partition("#")
    anchor: str = f"#{fragment}" if fragment else ""
    resolved: str = posixpath.normpath(
        posixpath.join(posixpath.dirname(post.source), path)
    )

    if resolved in slugs:
        return f"/blog/{slugs[resolved]}{anchor}"

    kind: str = "tree" if (REPO / resolved).is_dir() else "blob"

    return f"{GITHUB}/{kind}/{BRANCH}/{resolved}{anchor}"


def rewrite_links(text: str, post: Post, slugs: dict[str, str]) -> str:
    """
    Rewrite every link target in a document, leaving fenced code alone.

    :param text: The markdown
    :param post: The post it becomes
    :param slugs: Every post in the bundle, by its source path
    :return: The markdown with its links rewritten
    :rtype: str
    """

    out: list[str] = []
    fence: str | None = None

    for line in text.splitlines(keepends=True):
        marker = re.match(r"\s*(`{3,}|~{3,})", line)

        if marker and (fence is None or marker.group(1).startswith(fence)):
            fence = None if fence else marker.group(1)
            out.append(line)
            continue

        if fence is None:
            line = INLINE_LINK.sub(
                lambda m: m.group(1) + rewrite(m.group(2), post, slugs) + m.group(3),
                line,
            )
            line = REFERENCE.sub(
                lambda m: m.group(1) + rewrite(m.group(2), post, slugs), line
            )

        out.append(line)

    return "".join(out)


def check(text: str, post: Post) -> None:
    """
    Refuse a post the portfolio would render unsafely or refuse to deploy.

    :param text: The post's markdown, front matter included
    :param post: The post, for the message
    :raises Refused: On raw HTML, or a string the content guard refuses
    """

    md = MarkdownIt("commonmark", {"html": True}).enable("table")

    for token in md.parse(text):
        children = token.children or []

        for found in (token, *children):
            if found.type in {"html_block", "html_inline"}:
                raise Refused(
                    f"{post.source} has raw HTML outside a code span, which "
                    f"Astro would render: {found.content.strip()!r}"
                )

    for name, pattern in REFUSED:
        for match in pattern.finditer(text):
            if name == "email address" and ALLOWED_ADDRESSES.search(match.group()):
                continue

            raise Refused(
                f"{post.source} contains a {name} ({match.group()!r}), which "
                "the portfolio's content guard refuses to publish"
            )


def written_on(source: str) -> str:
    """
    The date a write-up last changed, for the post's ``date``.

    :param source: The write-up's path in the repository
    :return: An ISO date: the last commit to touch it, or today outside a clone
    :rtype: str
    """

    # Fixed argv; git from PATH, as every developer and CI runner has it.
    argv: list[str] = ["git", "log", "-1", "--format=%cs", "--", source]
    result = subprocess.run(  # noqa: S603
        argv,
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )
    date: str = result.stdout.strip()

    # Outside a clone -- an unpacked sdist, an export -- there is no history to
    # read, and the day it was built is the honest fallback.
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        return dt.date.today().isoformat()

    return date


def quoted(value: str) -> str:
    """
    A YAML double-quoted scalar.

    :param value: The text
    :return: The text, quoted and escaped
    :rtype: str
    """

    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def convert(post: Post, slugs: dict[str, str]) -> str:
    """
    Turn one write-up into a portfolio post.

    :param post: The post to write
    :param slugs: Every post in the bundle, by its source path
    :return: The post's file contents
    :rtype: str
    """

    text: str = (REPO / post.source).read_text(encoding="utf-8")
    first, _, body = text.partition("\n")

    if not first.startswith("# "):
        raise Refused(f"{post.source} does not open with a title")

    # The portfolio renders the title from the front matter.
    title: str = first.removeprefix("# ").strip()

    if len(title) > TITLE_MAX:
        raise Refused(f"{post.source}'s title is over {TITLE_MAX} characters")

    if len(post.description) > DESCRIPTION_MAX:
        raise Refused(f"{post.slug}'s description is over {DESCRIPTION_MAX}")

    tags: str = ", ".join(quoted(tag) for tag in post.tags)
    front: str = (
        "---\n"
        f"title: {quoted(title)}\n"
        f"description: {quoted(post.description)}\n"
        f"date: {written_on(post.source)}\n"
        f"tags: [{tags}]\n"
        "draft: true\n"
        "---\n"
    )
    series: str = SERIES.format(overview=EXISTING["docs/security-case-study.md"])
    result: str = front + "\n" + series + rewrite_links(body, post, slugs)
    check(result, post)

    return result


README = """\
# StonkSmith write-ups for the portfolio

Built by `scripts/build_portfolio_bundle.py` in the StonkSmith repository,
from the markdown there. Rebuild rather than edit: a fix to a report belongs
in StonkSmith, and reaches here on the next build.

Copy the posts in:

    cp -R src/content/blog/. <portfolio>/src/content/blog/

Every post is `draft: true`, so nothing is published until you flip it. Run
`npm run verify` in the portfolio before you do: the content guard scans
drafts too.

| Post | From |
| --- | --- |
{rows}

Links between these posts point at their `/blog/` addresses, and a link to
the StonkSmith case study points at the post you already have,
`/blog/pentesting-my-own-finance-app`, which is the overview the rest of these
hang off. Every other link points at the file on GitHub.
"""


def build(out: Path) -> list[Path]:
    """
    Write the whole bundle into a directory, replacing anything there.

    :param out: The directory to write into
    :return: Every file written
    :rtype: list[Path]
    """

    slugs: dict[str, str] = {
        **EXISTING,
        **{post.source: post.slug for post in POSTS},
    }
    posts: dict[Path, str] = {
        out / BLOG / f"{post.slug}.md": convert(post, slugs) for post in POSTS
    }

    # Converted first, so a refused post leaves nothing half-written.
    if out.exists():
        shutil.rmtree(out)

    (out / BLOG).mkdir(parents=True)
    written: list[Path] = []

    for path, text in posts.items():
        path.write_text(text, encoding="utf-8")
        written.append(path)

    rows: str = "\n".join(
        f"| `/blog/{post.slug}` | `{post.source}` |" for post in POSTS
    )
    readme: Path = out / "README.md"
    readme.write_text(README.format(rows=rows), encoding="utf-8")
    written.append(readme)

    return written


def main(argv: list[str] | None = None) -> int:
    """
    Build the bundle into the directory named on the command line.

    :param argv: Arguments, for tests; the process's own when omitted
    :return: The exit status
    :rtype: int
    """

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("out", type=Path, help="directory to write the bundle into")
    args = parser.parse_args(argv)

    try:
        written: list[Path] = build(args.out)
    except Refused as refused:
        print(f"[-] {refused}", file=sys.stderr)
        return 1

    for path in written:
        print(path.relative_to(args.out))

    return 0


if __name__ == "__main__":
    sys.exit(main())
