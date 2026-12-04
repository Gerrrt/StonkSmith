"""The brief may run no script and fetch nothing, even if a value slips past escape.

Account names, symbols and transaction descriptions come out of signed-in
brokerage pages and include fields the account holder types, and the brief is
the one place they are rendered as HTML and opened as a file:// page.
tests/test_brief_escapes_scraped_text.py holds every field to escape(). That is
the first line, and it holds only for the fields that exist today: the next one
added without escape() would put markup on the page and nothing would notice.

The Content-Security-Policy is the second line. With default-src 'none' and only
inline styles allowed, an injected <script> does not run, an injected <img> does
not beacon a balance to another host, and an injected <form> cannot post one.
It was checked in Chromium: an unescaped <script> in the rendered page ran
without the policy and did not run with it, and the page's styles still applied.
"""

import datetime as dt
import re
import unittest

from config_isolation import UserConfigMixin
from stonksmith.etc.brief import Brief, BriefState
from stonksmith.etc.brief_html import CONTENT_SECURITY_POLICY, render

NOW: dt.datetime = dt.datetime(2026, 8, 14, 6, 30, tzinfo=dt.UTC)


class ThePageCarriesALockedDownPolicy(UserConfigMixin, unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()
        self.page: str = render(
            brief=Brief(
                state=BriefState.FRESH,
                as_of="2026-08-13",
                since="2026-08-12",
                total=1000.0,
                delta=10.0,
                observed=1,
            ),
            now=NOW,
        )

    def test_the_policy_is_in_the_head_before_any_content(self) -> None:
        # A meta CSP only governs what is parsed after it. Placed below the
        # first scraped value, it would not cover that value.
        head = self.page.split("</head>", 1)[0]
        meta = head.find('http-equiv="Content-Security-Policy"')

        self.assertNotEqual(meta, -1, "no Content-Security-Policy in <head>")
        self.assertLess(meta, head.find("<title>"))

    def test_nothing_is_allowed_by_default(self) -> None:
        directives = dict(
            part.strip().split(" ", 1)
            for part in CONTENT_SECURITY_POLICY.split(";")
            if part.strip()
        )

        self.assertEqual(directives["default-src"], "'none'")
        self.assertNotIn("script-src", directives)
        self.assertEqual(directives["form-action"], "'none'")
        self.assertEqual(directives["base-uri"], "'none'")

    def test_the_page_needs_nothing_the_policy_refuses(self) -> None:
        # The policy is only safe to ship if the page has no script and no
        # remote asset of its own; otherwise it would break the brief.
        self.assertNotIn("<script", self.page)
        self.assertIsNone(re.search(r'(src|href)="https?://(?!finance)', self.page))


if __name__ == "__main__":
    unittest.main()
