"""Render the user guide into a small static site for GitHub Pages.

The site is for someone who wants to *use* StonkSmith: install it, run it for
the first time, look up a command, look up a config option. The deep security
material -- the threat model, the assessment reports, the CTF walkthroughs --
stays in the repository and is written up for the author's portfolio by
scripts/build_portfolio_bundle.py; the site points at it through the one
Security page.

    uv run python scripts/build_site.py _site

The markdown stays the source. The four short pages under docs/site/ are the
only text written for the site, every command page is the chapter in docs/
that already explains that command, and the configuration reference is cut
from the default config the package ships, so neither can drift from what
they describe.

Three things the renderer has to get right, and which tests/
test_the_site_links_only_to_what_exists.py holds:

- **Links.** The documents link to each other as ``brokers.md`` and out to
  ``../tests/...`` and ``../src/...``. A link to another page on the site
  becomes that page's ``.html``; a link to anything else becomes the same file
  on GitHub, so a reader can still follow a chapter to the code behind it.
- **Fragments.** Headings get the id GitHub would give them, so a link into
  ``#the-daily-dashboard`` lands on the same heading here as it does there.
- **Raw HTML is text.** A chapter that quotes markup in prose must not have it
  run on the page. markdown-it's ``html`` option is off, so it is escaped.

markdown-it-py and Pygments come from uv.lock, through rich; nothing is added
to install this.
"""

import argparse
import html
import posixpath
import re
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from markdown_it import MarkdownIt
from pygments import highlight
from pygments.formatters import HtmlFormatter
from pygments.lexers import get_lexer_by_name
from pygments.util import ClassNotFound

REPO = Path(__file__).resolve().parent.parent

#: Where a link to a file that is not on the site goes instead.
GITHUB = "https://github.com/Gerrrt/StonkSmith"
BRANCH = "main"


@dataclass(frozen=True)
class Page:
    """One file in the repository and the address it is served at."""

    source: str
    target: str
    nav: str | None = None
    #: Set for the shipped config, which is not markdown and is cut into one
    #: section per option group by :func:`config_markdown`.
    config: bool = False


#: Every page on the site, in navigation order. ``source`` is relative to the
#: repository root and ``target`` to the site root. A page with no ``nav`` is
#: reached from another page's links rather than from the top bar.
PAGES: tuple[Page, ...] = (
    Page("docs/site/index.md", "index.html", "Home"),
    Page("docs/site/install.md", "install.html", "Install"),
    Page("docs/site/quickstart.md", "quickstart.html", "Quickstart"),
    Page("docs/site/commands.md", "commands.html", "Commands"),
    Page(
        "src/stonksmith/etc/stonksmith.conf",
        "configuration.html",
        "Configuration",
        config=True,
    ),
    Page("SECURITY.md", "security.html", "Security"),
    # One page per command, each the chapter that already documents it.
    Page("docs/brokers.md", "brokers.html"),
    Page("docs/database.md", "database.html"),
    Page("docs/sheet.md", "sheet.html"),
    Page("docs/brief.md", "brief.html"),
    Page("docs/audit.md", "audit.html"),
    Page("docs/harvest.md", "harvest.html"),
    Page("docs/retirement.md", "retirement.html"),
    Page("docs/cashflow.md", "cashflow.html"),
    Page("docs/review.md", "review.html"),
    Page("docs/wealthfolio.md", "wealthfolio.html"),
    Page("docs/backups.md", "backups.html"),
    Page("docs/scheduling.md", "scheduling.html"),
)

#: Files the pages show rather than link to, copied to the same place under
#: the site root. An image left on GitHub would be a link to an HTML page, not
#: a picture.
ASSETS: tuple[str, ...] = (
    "docs/images/brief-demo.png",
    "docs/images/cashflow-demo.png",
    "docs/images/retirement-demo.png",
)

#: Where the configuration page's sections come from, and the first lines of
#: the page above them.
CONFIG_INTRO = """\
# Configuration

Every option StonkSmith reads lives in one file,
`~/.stonksmith/stonksmith.conf`. The first `stonksmithdb` run writes it, as a
copy of the default below, and makes it readable by you alone.

This page *is* that default, one section at a time: every option and the
comment that explains it, exactly as the package ships them. Edit your copy,
not this one.

Options that take a list take **one entry per line**, indented under a bare
key. The key line itself carries nothing:

```ini
[SNAPTRADE]
exclude_accounts =
    Schwab / Beneficiary A 529 Plan
```

So `grep exclude_accounts` prints `exclude_accounts =` and stops, which reads
as an empty setting when it is not. Open the file, or read the option through
Python's `configparser`, to see what it holds.
"""

#: The same slug rule tests/test_doc_cross_references.py checks the markdown
#: against, so a fragment that resolves on GitHub resolves here.
PUNCTUATION = re.compile(r"[^\w\- ]", re.UNICODE)

SCHEMES = ("http://", "https://", "mailto:")


def slug(title: str) -> str:
    """
    Render a heading the way GitHub renders it into an anchor.

    :param title: The heading's plain text
    :return: The fragment that links to it
    :rtype: str
    """

    text: str = re.sub(pattern=r"[`*_]", repl="", string=title)
    text = PUNCTUATION.sub(repl="", string=text.lower())

    return "-".join(text.split())


def rewrite(href: str, page: Page, sources: dict[str, Page]) -> str:
    """
    Point a link written for GitHub at the right place on the site.

    :param href: The link target as written in the markdown
    :param page: The page the link sits on
    :param sources: Every page on the site, by its source path
    :return: The target to render
    :rtype: str
    """

    if href.startswith(SCHEMES) or href.startswith("#"):
        return href

    path, _, fragment = href.partition("#")
    anchor: str = f"#{fragment}" if fragment else ""
    resolved: str = posixpath.normpath(
        posixpath.join(posixpath.dirname(page.source), path)
    )

    here: str = posixpath.dirname(page.target) or "."

    if resolved in sources:
        return posixpath.relpath(sources[resolved].target, here) + anchor

    if resolved in ASSETS:
        return posixpath.relpath(asset_target(resolved), here)

    kind: str = "tree" if (REPO / resolved).is_dir() else "blob"

    return f"{GITHUB}/{kind}/{BRANCH}/{resolved}{anchor}"


def asset_target(source: str) -> str:
    """
    Where a copied asset lands, relative to the site root.

    :param source: The asset's path in the repository
    :return: Its path on the site: the same path, without the ``docs/``
    :rtype: str
    """

    return source.removeprefix("docs/")


def config_markdown(text: str) -> str:
    """
    Turn the shipped config into a page: one heading and one block a section.

    Each section's comments sit *above* its ``[HEADER]`` in the file, so a
    section is cut from the line after the previous section's last value to
    its own last value, and the comments travel with the options they explain.

    :param text: The default config, as the package ships it
    :return: The configuration page's markdown
    :rtype: str
    """

    lines: list[str] = text.splitlines()
    headers: list[int] = [
        index for index, line in enumerate(lines) if re.match(r"\[[A-Z]+\]$", line)
    ]
    parts: list[str] = [CONFIG_INTRO]
    start: int = 0

    for position, header in enumerate(headers):
        following: int = (
            headers[position + 1] if position + 1 < len(headers) else len(lines)
        )
        end: int = header + 1

        # The last value line before the next section's comments begin.
        for index in range(header + 1, following):
            if lines[index].strip() and not lines[index].startswith("#"):
                end = index + 1

        block: str = "\n".join(lines[start:end]).strip("\n")
        parts.append(f"## {lines[header]}\n\n```ini\n{block}\n```\n")
        start = end

    return "\n".join(parts)


def highlighter(code: str, language: str, _attrs: Any) -> str:
    """
    Colour a fenced block with Pygments, or leave it to markdown-it's escaping.

    :param code: The block's contents
    :param language: The fence's info string
    :param _attrs: Unused; markdown-it passes the fence's attributes
    :return: Highlighted HTML, or an empty string to fall back to plain
    :rtype: str
    """

    try:
        lexer = get_lexer_by_name(language or "text")
    except ClassNotFound:
        return ""

    return highlight(code, lexer, HtmlFormatter(nowrap=True))


def renderer() -> MarkdownIt:
    """
    A CommonMark renderer with GitHub's tables, and raw HTML left as text.

    :return: The configured renderer
    :rtype: MarkdownIt
    """

    return (
        MarkdownIt("commonmark", {"html": False, "highlight": highlighter})
        .enable("table")
        .enable("strikethrough")
    )


def render(page: Page, sources: dict[str, Page]) -> tuple[str, str]:
    """
    Render one page's markdown to an HTML body.

    :param page: The page to render
    :param sources: Every page on the site, by its source path
    :return: The page's title and its body HTML
    :rtype: tuple[str, str]
    """

    md: MarkdownIt = renderer()
    text: str = (REPO / page.source).read_text(encoding="utf-8")
    tokens = md.parse(config_markdown(text) if page.config else text)
    title: str = page.nav or page.target
    seen: dict[str, int] = {}

    for index, token in enumerate(tokens):
        if token.type == "heading_open":
            inline = tokens[index + 1]
            text: str = "".join(
                child.content
                for child in inline.children or []
                if child.type in {"text", "code_inline"}
            )
            base: str = slug(text)
            count: int = seen.get(base, 0)
            seen[base] = count + 1
            token.attrSet("id", base if count == 0 else f"{base}-{count}")

            if token.tag == "h1" and title == (page.nav or page.target):
                title = text

        for child in token.children or []:
            if child.type == "link_open":
                child.attrSet(
                    "href", rewrite(str(child.attrGet("href")), page, sources)
                )
            elif child.type == "image":
                child.attrSet("src", rewrite(str(child.attrGet("src")), page, sources))

    return title, md.renderer.render(tokens, md.options, {})


def navigation(page: Page) -> str:
    """
    The site's top navigation, with links relative to this page.

    :param page: The page the navigation sits on
    :return: The navigation HTML
    :rtype: str
    """

    here: str = posixpath.dirname(page.target) or "."
    items: list[str] = []

    for entry in PAGES:
        if entry.nav is None:
            continue

        current: str = ' aria-current="page"' if entry is page else ""
        href: str = posixpath.relpath(entry.target, here)
        items.append(
            f'<li><a href="{html.escape(href)}"{current}>'
            f"{html.escape(entry.nav)}</a></li>"
        )

    return "\n".join(items)


def frame(page: Page, title: str, body: str) -> str:
    """
    Wrap a rendered body in the site's page.

    :param page: The page being written
    :param title: The page title
    :param body: The rendered markdown
    :return: A complete HTML document
    :rtype: str
    """

    here: str = posixpath.dirname(page.target) or "."
    css: str = posixpath.relpath("style.css", here)
    source: str = f"{GITHUB}/blob/{BRANCH}/{page.source}"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)} · StonkSmith</title>
<meta name="description" content="How to install, run and configure \
StonkSmith, a self-hosted tool that pulls every investment account into one \
place.">
<link rel="stylesheet" href="{html.escape(css)}">
</head>
<body>
<header>
<nav aria-label="Site">
<ul>
{navigation(page)}
</ul>
</nav>
</header>
<main>
{body}
</main>
<footer>
<p><a href="{html.escape(source)}">View this page's source</a> ·
<a href="{GITHUB}">StonkSmith on GitHub</a></p>
</footer>
</body>
</html>
"""


STYLE = """\
:root {
  color-scheme: light dark;
  --fg: #1f2328; --muted: #59636e; --bg: #ffffff; --panel: #f6f8fa;
  --line: #d1d9e0; --link: #0969da; --accent: #1a7f37;
}
@media (prefers-color-scheme: dark) {
  :root {
    --fg: #e6edf3; --muted: #9198a1; --bg: #0d1117; --panel: #151b23;
    --line: #3d444d; --link: #4493f8; --accent: #3fb950;
  }
}
* { box-sizing: border-box; }
body {
  margin: 0; color: var(--fg); background: var(--bg);
  font: 16px/1.6 -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica,
    Arial, sans-serif;
}
header { border-bottom: 1px solid var(--line); background: var(--panel); }
nav ul {
  max-width: 60rem; margin: 0 auto; padding: 0.75rem 1.25rem;
  list-style: none; display: flex; flex-wrap: wrap; gap: 0.25rem 1.25rem;
}
nav a { color: var(--fg); text-decoration: none; font-weight: 500; }
nav a[aria-current="page"] { color: var(--accent); }
nav a:hover { color: var(--link); }
main { max-width: 52rem; margin: 0 auto; padding: 1.5rem 1.25rem 3rem; }
footer {
  border-top: 1px solid var(--line); color: var(--muted);
  font-size: 0.9rem; text-align: center; padding: 1rem;
}
a { color: var(--link); }
h1, h2, h3 { line-height: 1.25; scroll-margin-top: 1rem; }
h1 { font-size: 2rem; margin-top: 0.5rem; }
h2 {
  margin-top: 2.25rem; padding-bottom: 0.3rem;
  border-bottom: 1px solid var(--line);
}
code {
  font: 0.875em ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  background: var(--panel); padding: 0.15em 0.35em; border-radius: 4px;
}
pre {
  background: var(--panel); border: 1px solid var(--line);
  border-radius: 6px; padding: 1rem; overflow-x: auto; line-height: 1.45;
}
pre code { background: none; padding: 0; }
table { border-collapse: collapse; display: block; overflow-x: auto; }
th, td { border: 1px solid var(--line); padding: 0.4rem 0.75rem; }
th { background: var(--panel); text-align: left; }
/* A key-value table with no header row, which GitHub renders the same way. */
thead:not(:has(th:not(:empty))) { display: none; }
img { max-width: 100%; height: auto; }
blockquote {
  margin: 0; padding: 0 1rem; color: var(--muted);
  border-left: 0.25rem solid var(--line);
}
"""


def build(out: Path) -> list[Path]:
    """
    Write the whole site into a directory, replacing anything there.

    :param out: The directory to write into
    :return: Every file written
    :rtype: list[Path]
    """

    if out.exists():
        shutil.rmtree(out)

    out.mkdir(parents=True)
    sources: dict[str, Page] = {page.source: page for page in PAGES}
    written: list[Path] = []

    for page in PAGES:
        title, body = render(page, sources)
        target: Path = out / page.target
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(frame(page, title, body), encoding="utf-8")
        written.append(target)

    for asset in ASSETS:
        copied: Path = out / asset_target(asset)
        copied.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO / asset, copied)
        written.append(copied)

    light: str = HtmlFormatter(style="default").get_style_defs("pre code")
    dark: str = HtmlFormatter(style="github-dark").get_style_defs("pre code")
    style: Path = out / "style.css"
    style.write_text(
        # Pygments gives the block its own background; the frame's panel wins.
        f"{STYLE}{light}\n@media (prefers-color-scheme: dark) {{\n{dark}\n}}\n"
        "pre code { background: none; }\n",
        encoding="utf-8",
    )
    written.append(style)

    return written


def main(argv: list[str] | None = None) -> int:
    """
    Build the site into the directory named on the command line.

    :param argv: Arguments, for tests; the process's own when omitted
    :return: The exit status
    :rtype: int
    """

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("out", type=Path, help="directory to write the site into")
    args = parser.parse_args(argv)

    for path in build(args.out):
        print(path.relative_to(args.out))

    return 0


if __name__ == "__main__":
    sys.exit(main())
