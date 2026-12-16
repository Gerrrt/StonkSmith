# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""A push to a self-hosted Wealthfolio sends its token only where it was told.

``wealthfolio --push`` could only find the desktop app, by its lock file on
this machine. A Wealthfolio run as a web server, in a home lab, was out of
reach: it writes no lock file, and its MCP endpoint is on another host. The
operator saw Wealthfolio's own "AI agent access is off on this server" and had
no way to point the push at it.

``[WEALTHFOLIO] url`` now names the server. The request carries a bearer token
that can rewrite the portfolio's holdings, so:

* the URL must be https, or plain http to 127.0.0.1 or [::1] and nothing else,
  not even ``localhost``, which is a name a resolver can be told anything about;
* a URL with a user, a query or a fragment is refused, not trimmed;
* ``[WEALTHFOLIO] ca_file`` names the private CA a lab's certificate comes
  from, and is then the only CA trusted;
* the client ignores proxy settings and follows no redirect, as the desktop
  client does;
* a server that cannot be reached, has its MCP endpoint off, or refuses the
  token fails the run in one line, with the token never printed;
* a URL that is refused stops the push. It does not fall back to the desktop
  app, which would be pushing somewhere the operator did not ask for.
"""

import datetime as dt
import ssl
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import httpx

from config_isolation import UserConfigMixin
from home_isolation import isolated_home_env
from stonksmith.etc.config import WealthfolioServer, get_wealthfolio_server
from stonksmith.etc.demo import seed_home, write_history
from stonksmith.etc.wealthfolio_push import run_push, server_http
from test_wealthfolio_push_saves_only_what_it_can_name import (
    LABEL,
    NAME,
    ROWS,
    TOKEN,
    FakeWealthfolio,
    exported,
)

SERVER = WealthfolioServer(endpoint="https://wealthfolio.lab.example/mcp", ca_file=None)


class Getter(UserConfigMixin, unittest.TestCase):
    """Set ``config_body`` per test through ``read``."""

    def read(self, body: str) -> tuple[WealthfolioServer | None, list[str]]:
        path: Path = Path(self._config_home.name) / "stonksmith.conf"
        path.write_text("[WEALTHFOLIO]\n" + body)

        import stonksmith.etc.config as etc_config

        etc_config.reset_config_cache()

        return get_wealthfolio_server()


class TheUrlIsHttpsOrLoopback(Getter):
    def test_no_url_means_the_desktop_app(self) -> None:
        self.assertEqual(self.read(""), (None, []))

    def test_an_https_url_gets_the_mcp_path(self) -> None:
        for url in (
            "https://wealthfolio.lab.example",
            "https://wealthfolio.lab.example/",
            "https://wealthfolio.lab.example/mcp",
        ):
            with self.subTest(url=url):
                server, refused = self.read(f"url = {url}\n")

                self.assertEqual(refused, [])
                assert server is not None
                self.assertEqual(server.endpoint, "https://wealthfolio.lab.example/mcp")

    def test_plain_http_is_only_for_loopback(self) -> None:
        server, refused = self.read("url = http://127.0.0.1:8088\n")

        self.assertEqual(refused, [])
        assert server is not None
        self.assertEqual(server.endpoint, "http://127.0.0.1:8088/mcp")

        for url in (
            "http://wealthfolio.lab.example",
            "http://10.0.99.40:8088",
            "http://localhost:8088",
        ):
            with self.subTest(url=url):
                server, refused = self.read(f"url = {url}\n")

                self.assertIsNone(server)
                self.assertIn("in clear", refused[0])

    def test_what_is_not_a_plain_https_url_is_refused(self) -> None:
        for url in (
            "ftp://wealthfolio.lab.example",
            "wealthfolio.lab.example",
            "https://user:pw@wealthfolio.lab.example",
            "https://wealthfolio.lab.example/?next=evil",
            "https://wealthfolio.lab.example/#x",
            "https://wealthfolio.lab.example:99999",
            "https://",
        ):
            with self.subTest(url=url):
                server, refused = self.read(f"url = {url}\n")

                self.assertIsNone(server)
                self.assertEqual(len(refused), 1)

    def test_a_ca_file_must_exist(self) -> None:
        server, refused = self.read(
            "url = https://wealthfolio.lab.example\nca_file = /nonexistent/ca.pem\n"
        )

        self.assertIsNone(server)
        self.assertIn("ca_file", refused[0])

        ca: Path = Path(self._config_home.name) / "tier-ca.pem"
        ca.write_text("not read here\n")
        server, refused = self.read(
            f"url = https://wealthfolio.lab.example\nca_file = {ca}\n"
        )

        self.assertEqual(refused, [])
        assert server is not None
        self.assertEqual(server.ca_file, ca)

    def test_a_ca_file_without_a_url_is_reported(self) -> None:
        server, refused = self.read("ca_file = /tmp/ca.pem\n")

        self.assertIsNone(server)
        self.assertEqual(len(refused), 1)


class TheTokenGoesOnlyToTheServer(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # Never written: a server push must not need or read it.
        self.lock = Path(self.tmp.name) / "mcp.lock"

    def push(self, factory: Any) -> tuple[list[str], bool]:
        return run_push(
            export=exported(ROWS),
            mapping={LABEL: NAME},
            token=TOKEN,
            lock=self.lock,
            http_factory=factory,
            alive=lambda pid: self.fail("a server push read a lock file"),
            server=SERVER,
        )

    def test_a_push_goes_to_the_server_and_nowhere_else(self) -> None:
        server = FakeWealthfolio()
        lines, failed = self.push(server.factory)

        self.assertFalse(failed, lines)
        self.assertIn("commit_holdings_snapshot", server.tools_called())

        for request in server.requests:
            self.assertEqual(request.url.scheme, "https")
            self.assertEqual(request.url.host, "wealthfolio.lab.example")
            self.assertEqual(request.url.path, "/mcp")
            self.assertEqual(request.headers["authorization"], f"Bearer {TOKEN}")

    def test_a_server_that_cannot_be_reached_fails_once(self) -> None:
        def down(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("Name or service not known", request=request)

        lines, failed = self.push(
            lambda: httpx.Client(transport=httpx.MockTransport(down))
        )

        self.assertTrue(failed)
        self.assertEqual(len(lines), 2)
        self.assertIn("could not reach", lines[1])

    def test_a_certificate_from_an_unknown_ca_names_the_fix(self) -> None:
        def untrusted(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError(
                "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed",
                request=request,
            )

        lines, failed = self.push(
            lambda: httpx.Client(transport=httpx.MockTransport(untrusted))
        )

        self.assertTrue(failed)
        self.assertIn("ca_file", lines[-1])

    def test_mcp_switched_off_fails_before_any_tool(self) -> None:
        server = FakeWealthfolio(status=404)
        lines, failed = self.push(server.factory)

        self.assertTrue(failed)
        self.assertEqual(server.calls, [])
        self.assertIn("WF_MCP_ENABLED", lines[-1])

    def test_a_refused_token_fails_without_printing_it(self) -> None:
        server = FakeWealthfolio(status=401)
        lines, failed = self.push(server.factory)

        self.assertTrue(failed)
        self.assertIn("refused the token", lines[-1])
        self.assertNotIn(TOKEN, "\n".join(lines))


class TheClientIsHeldToItsCertificate(unittest.TestCase):
    def test_proxies_and_redirects_are_ignored(self) -> None:
        with mock.patch.dict(
            "os.environ", {"HTTPS_PROXY": "http://proxy.invalid:3128"}
        ):
            client = server_http(SERVER)

        with client:
            self.assertFalse(client.trust_env)
            self.assertFalse(client.follow_redirects)

    def test_a_ca_file_is_the_only_ca_trusted(self) -> None:
        ca = Path("/lab/tier-ca.pem")
        real = ssl.create_default_context()

        with mock.patch(
            "stonksmith.etc.wealthfolio_push.ssl.create_default_context",
            return_value=real,
        ) as context:
            server_http(WealthfolioServer(endpoint=SERVER.endpoint, ca_file=ca)).close()

        context.assert_called_once_with(cafile=str(ca))


class ARefusedUrlPushesNowhere(unittest.TestCase):
    def test_the_desktop_app_is_not_tried_instead(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            home = Path(name)
            today = dt.datetime.now(tz=dt.UTC).date()
            seed_home(home=home, through=today)
            write_history(
                workspace=home / ".stonksmith" / "workspaces" / "default",
                through=today,
            )
            config = home / ".stonksmith" / "stonksmith.conf"
            config.write_text(
                config.read_text()
                + "\n[WEALTHFOLIO]\nurl = http://wealthfolio.lab.example\n"
                "accounts =\n    Demo / Brokerage = Brokerage\n"
            )

            done = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "stonksmith.etc.stonksmithdb",
                    "wealthfolio",
                    "--push",
                ],
                env=isolated_home_env(str(home)),
                capture_output=True,
                text=True,
                check=False,
            )

            self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
            self.assertIn("in clear", done.stdout)
            self.assertIn("Not pushed until that is fixed", done.stdout)
            self.assertNotIn("Pushing to Wealthfolio", done.stdout)


if __name__ == "__main__":
    unittest.main()
