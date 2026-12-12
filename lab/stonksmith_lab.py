# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""
stonksmith_lab.py: a deliberately vulnerable StonkSmith, for practice.

**Do not deploy this.** Every challenge in lab/README.md is a real bug on
purpose. The server binds only to a loopback address and refuses any other, the
data is an invented household created fresh in a private temporary directory on
each start, and nothing here is imported by StonkSmith or shipped in its
release.

Each challenge has a fix that can be switched on with ``--patch``. The lab is
the same code either way, so the difference between the vulnerable branch and
the patched one is the whole lesson, and lab/writeups/ points at where the
real StonkSmith makes the same fix.

Run it::

    uv run python lab/stonksmith_lab.py            # every bug live
    uv run python lab/stonksmith_lab.py --patch all

Every request and every security-relevant action is written to an event log,
one JSON object per line, so lab/lab_detect.py can raise an alert for each
exploit. lab/blue-team/ explains what each alert sees and what it cannot.

Only the Python standard library is used, so the lab runs from a clone with
nothing installed beyond Python itself.
"""

import argparse
import csv
import hashlib
import io
import ipaddress
import json
import os
import secrets
import shutil
import sqlite3
import sys
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from html import escape
from html.parser import HTMLParser
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

#: Every challenge, by the name ``--patch`` takes.
CHALLENGES: tuple[str, ...] = ("sqli", "csv", "traversal", "xss", "idor")

#: The login the player is given. The other household's password is random.
PLAYER_USER = "demo"
PLAYER_PASSWORD = "demo"  # a published lab login, not a secret

#: The cookie a session rides on.
SESSION_COOKIE = "lab_session"

#: The policy the patched brief sends, matching the real brief's intent:
#: no script from anywhere, and inline style only.
CONTENT_SECURITY_POLICY = (
    "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'none'"
)

#: What a spreadsheet treats as the start of a formula (OWASP's list).
FORMULA_LEADS: tuple[str, ...] = ("=", "+", "-", "@", "\t", "\r")

#: Attributes a browser runs as script when they appear on any element.
EVENT_PREFIX = "on"

SCHEMA = """
CREATE TABLE households (
    id INTEGER PRIMARY KEY, name TEXT, username TEXT UNIQUE, password TEXT
);
CREATE TABLE accounts (
    id INTEGER PRIMARY KEY, household_id INTEGER, broker TEXT, name TEXT,
    alias TEXT, notes TEXT
);
CREATE TABLE holdings (
    id INTEGER PRIMARY KEY, household_id INTEGER, account_id INTEGER,
    symbol TEXT, name TEXT, units REAL, price REAL, note TEXT
);
CREATE TABLE vault (id INTEGER PRIMARY KEY, label TEXT, secret TEXT);
"""

#: (household, broker, account name). Ids follow this order, so the player's
#: own accounts are 1-3 and the neighbour's are 4-5: the IDOR is one guess away.
ACCOUNTS: tuple[tuple[int, str, str], ...] = (
    (1, "demo-brokerage", "Individual"),
    (1, "tsp", "TSP L 2050"),
    (1, "manual", "Kid's Account"),
    (2, "demo-brokerage", "Joint"),
    (2, "demo-brokerage", "Trust"),
)

#: (account id, symbol, fund name, units, price). Every figure is invented.
HOLDINGS: tuple[tuple[int, str, str, float, float], ...] = (
    (1, "VTI", "Vanguard Total Stock Market ETF", 41.0, 287.12),
    (1, "BND", "Vanguard Total Bond Market ETF", 60.0, 72.40),
    (2, "L2050", "TSP L 2050 Fund", 912.3, 18.44),
    (3, "SPYM", "SPDR Portfolio S&P 500 ETF", 22.5, 74.90),
    (4, "VXUS", "Vanguard Total International Stock ETF", 120.0, 66.31),
    (5, "SCHD", "Schwab US Dividend Equity ETF", 300.0, 28.15),
)


class EventLog:
    """
    The lab's security log: one JSON object per line, appended and flushed.

    JSON is the point, not a convenience. Every value a player controls -- a
    search, a note, an alias -- is written as a JSON string, so a newline in a
    payload is ``\\n`` inside one record and cannot forge a second one
    (CWE-117). The file is created ``0600``, like every file StonkSmith writes.

    :param path: Where to append. Created if missing.
    """

    def __init__(self, path: Path) -> None:
        self.path: Path = path
        self.lock = threading.Lock()
        fd: int = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        self.file = os.fdopen(fd, "a", encoding="utf-8")

    def emit(self, event: str, **fields: object) -> None:
        """
        Write one record.

        :param event: The record's type, such as ``http.request``.
        :param fields: The rest of the record.
        """
        stamp: str = datetime.now(UTC).isoformat(timespec="milliseconds")
        record: dict[str, object] = {"ts": stamp, "event": event, **fields}
        line: str = json.dumps(record, ensure_ascii=True)
        with self.lock:
            self.file.write(line + "\n")
            self.file.flush()

    def close(self) -> None:
        """Close the file."""
        with self.lock:
            self.file.close()


def session_id(token: str) -> str:
    """
    A name for a session that is safe to log.

    :param token: The session cookie's value.
    :return: The first 12 hex digits of its SHA-256. Enough to group one
        session's requests, and useless for replaying it.
    :rtype: str
    """
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:12]


def live_formula_cells(csv_text: str) -> int:
    """
    :param csv_text: An export.
    :return: How many of its cells a spreadsheet would run as a formula.
    :rtype: int
    """
    return sum(
        cell.startswith(FORMULA_LEADS)
        for row in csv.reader(io.StringIO(csv_text))
        for cell in row
    )


def new_flag(challenge: str) -> str:
    """
    Make a flag that cannot be read out of this file.

    :param challenge: The challenge's name, carried in the flag so a player can
        tell which one they solved.
    :return: ``SSLAB{<challenge>-<16 hex>}``, random on every start.
    :rtype: str
    """
    return f"SSLAB{{{challenge}-{secrets.token_hex(8)}}}"


@dataclass
class Lab:
    """
    One running lab: its database, its files, its flags and its sessions.

    :param patched: The challenges whose fix is switched on.
    :param log_path: Where the event log goes. By default it is inside the
        lab's temporary directory and is deleted with it.
    """

    patched: frozenset[str] = frozenset()
    log_path: Path | None = None
    root: Path = field(init=False)
    flags: dict[str, str] = field(init=False)
    db: sqlite3.Connection = field(init=False)
    sessions: dict[str, int] = field(init=False, default_factory=dict)
    lock: threading.Lock = field(init=False, default_factory=threading.Lock)
    log: EventLog = field(init=False)

    def __post_init__(self) -> None:
        unknown: set[str] = set(self.patched) - set(CHALLENGES)
        if unknown:
            raise ValueError(f"no such challenge: {', '.join(sorted(unknown))}")
        self.flags = {name: new_flag(name) for name in CHALLENGES}
        self.root = Path(tempfile.mkdtemp(prefix="stonksmith-lab-"))
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        self.log_path = self.log_path or self.root / "events.jsonl"
        self.log = EventLog(self.log_path)
        self.seed()

    def seed(self) -> None:
        """Create the invented households, their accounts and the lab's files."""
        self.db.executescript(SCHEMA)
        self.db.executemany(
            "INSERT INTO households (id, name, username, password) VALUES (?,?,?,?)",
            [
                (1, "Demo Household", PLAYER_USER, PLAYER_PASSWORD),
                (2, "Ridgeway Household", "ridgeway", secrets.token_urlsafe(24)),
            ],
        )
        for number, (household, broker, name) in enumerate(ACCOUNTS, start=1):
            notes: str = self.flags["idor"] if number == len(ACCOUNTS) else ""
            self.db.execute(
                "INSERT INTO accounts (id, household_id, broker, name, alias, notes)"
                " VALUES (?,?,?,?,?,?)",
                (number, household, broker, name, f"{broker} / {name}", notes),
            )
        for account, symbol, fund, units, price in HOLDINGS:
            household: int = ACCOUNTS[account - 1][0]
            self.db.execute(
                "INSERT INTO holdings (household_id, account_id, symbol, name,"
                " units, price, note) VALUES (?,?,?,?,?,?,'')",
                (household, account, symbol, fund, units, price),
            )
        self.db.execute(
            "INSERT INTO vault (label, secret) VALUES ('sqli', ?)",
            (self.flags["sqli"],),
        )
        self.db.commit()

        reports: Path = self.root / "reports"
        reports.mkdir()
        (reports / "brief-2026-12.html").write_text(
            "<h1>December brief</h1><p>Net worth up 1.2% on the month.</p>",
            encoding="utf-8",
        )
        private: Path = self.root / "private"
        private.mkdir()
        (private / "flag.txt").write_text(self.flags["traversal"], encoding="utf-8")

    def close(self) -> None:
        """Close the database and the log, and delete the lab's directory."""
        self.db.close()
        self.log.close()
        shutil.rmtree(self.root, ignore_errors=True)

    def is_patched(self, challenge: str) -> bool:
        """
        :param challenge: A name from :data:`CHALLENGES`.
        :return: Whether that challenge's fix is on.
        :rtype: bool
        """
        return challenge in self.patched

    # -- sessions -----------------------------------------------------------

    def login(self, username: str, password: str) -> str | None:
        """
        Check a login. Not one of the challenges: this query is bound.

        :param username: The submitted username.
        :param password: The submitted password.
        :return: A new session token, or None when the login is wrong.
        :rtype: str | None
        """
        with self.lock:
            row = self.db.execute(
                "SELECT id, password FROM households WHERE username = ?", (username,)
            ).fetchone()
        if row is None or not secrets.compare_digest(row[1], password):
            self.log.emit("auth.login", username=username, outcome="failure")
            return None
        self.log.emit("auth.login", username=username, outcome="success")
        token: str = secrets.token_urlsafe(32)
        self.sessions[token] = row[0]
        return token

    # -- challenge 1: SQL injection -----------------------------------------

    def search_holdings(self, household: int, query: str) -> list[tuple]:
        """
        The holdings search.

        :param household: The signed-in household.
        :param query: Text the symbol should contain.
        :return: (symbol, name, units, price) rows.
        :rtype: list[tuple]
        :raises sqlite3.Error: When the query does not parse -- which, in the
            vulnerable branch, the player can cause.
        """
        try:
            rows: list[tuple] = self.run_search(household, query)
        except sqlite3.Error as error:
            self.log.emit(
                "search",
                household=household,
                query=query,
                outcome="error",
                error=str(error),
            )
            raise
        # Telemetry, not a fix: a search should only ever return the household's
        # own holdings, so a row that is not one of them is data leaving.
        with self.lock:
            own: set[tuple] = set(
                self.db.execute(
                    "SELECT symbol, name FROM holdings WHERE household_id = ?",
                    (household,),
                ).fetchall()
            )
        foreign: int = sum((row[0], row[1]) not in own for row in rows)
        self.log.emit(
            "search",
            household=household,
            query=query,
            outcome="ok",
            rows=len(rows),
            foreign_rows=foreign,
        )
        return rows

    def run_search(self, household: int, query: str) -> list[tuple]:
        """The query itself, vulnerable unless patched."""
        with self.lock:
            if self.is_patched("sqli"):
                return self.db.execute(
                    "SELECT symbol, name, units, price FROM holdings"
                    " WHERE household_id = ? AND symbol LIKE ?",
                    (household, f"%{query}%"),
                ).fetchall()
            # VULNERABLE: the search text is pasted into the SQL.
            sql: str = (
                "SELECT symbol, name, units, price FROM holdings"
                f" WHERE household_id = {household} AND symbol LIKE '%{query}%'"
            )
            return self.db.execute(sql).fetchall()

    # -- challenge 2: CSV formula injection ---------------------------------

    def set_note(self, household: int, holding: int, note: str) -> bool:
        """
        Save a free-text note on one of the household's own holdings.

        :return: Whether a holding of theirs was updated.
        :rtype: bool
        """
        with self.lock:
            cursor = self.db.execute(
                "UPDATE holdings SET note = ? WHERE id = ? AND household_id = ?",
                (note, holding, household),
            )
            self.db.commit()
        saved: bool = cursor.rowcount == 1
        self.log.emit(
            "holding.note",
            household=household,
            holding=holding,
            note=note,
            outcome="saved" if saved else "refused",
        )
        return saved

    def export_csv(self, household: int) -> str:
        """
        The household's holdings as CSV, notes included.

        :param household: The signed-in household.
        :return: The CSV text.
        :rtype: str
        """
        with self.lock:
            rows = self.db.execute(
                "SELECT id, symbol, name, units, price, note FROM holdings"
                " WHERE household_id = ? ORDER BY id",
                (household,),
            ).fetchall()
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(["id", "symbol", "name", "units", "price", "note"])
        for row in rows:
            writer.writerow([self.csv_cell(value) for value in row])
        return out.getvalue()

    def csv_cell(self, value: object) -> object:
        """
        One cell of the export. The patched branch is StonkSmith's own fix.

        :param value: The raw value.
        :return: The value, or text a spreadsheet will not run.
        :rtype: object
        """
        if (
            self.is_patched("csv")
            and isinstance(value, str)
            and value.startswith(FORMULA_LEADS)
        ):
            return "'" + value
        return value

    def auditor_opens_export(self, household: int) -> str:
        """
        The simulated auditor: downloads the export and opens it in a spreadsheet.

        No spreadsheet runs here. A cell that a spreadsheet would treat as a
        formula is the finding, and the auditor's reply says what such a formula
        could have reached on the auditor's machine.

        :param household: Whose export the auditor was asked to review.
        :return: The auditor's reply.
        :rtype: str
        """
        export: str = self.export_csv(household)
        self.log.emit(
            "auditor.review",
            household=household,
            live_formulas=live_formula_cells(export),
        )
        for row in csv.reader(io.StringIO(export)):
            for cell in row:
                if cell.startswith(FORMULA_LEADS):
                    return (
                        f"The auditor's spreadsheet evaluated {cell!r}. A formula "
                        "can read the auditor's other open sheets; the one beside "
                        f"this export said: {self.flags['csv']}"
                    )
        return "The auditor reviewed the export. Every cell was plain text."

    # -- challenge 3: path traversal ----------------------------------------

    def read_report(self, name: str, household: int | None = None) -> str | None:
        """
        A saved report, by file name.

        The vulnerable branch checks the resolved path against the lab's own
        directory rather than ``reports/``. That is the bug the player finds, and
        it is also what keeps the lab from serving any file on the host.

        :param name: The file name the request asked for.
        :param household: Who asked, for the log.
        :return: The report, or None when it is refused or missing.
        :rtype: str | None
        """
        root: Path = self.root.resolve()
        reports: Path = (self.root / "reports").resolve()
        wanted: Path = (reports / name).resolve()
        fence: Path = reports if self.is_patched("traversal") else root
        outcome: str = "served"
        if not wanted.is_relative_to(fence):
            outcome = "refused"
        elif not wanted.is_file():
            outcome = "missing"
        self.log.emit(
            "report.read",
            household=household,
            requested=name,
            # Where the name landed, said relative to the lab so the log never
            # carries a path from the host.
            resolved=(
                wanted.relative_to(root).as_posix()
                if wanted.is_relative_to(root)
                else "<outside the lab>"
            ),
            in_reports=wanted.is_relative_to(reports),
            outcome=outcome,
        )
        if outcome != "served":
            return None
        return wanted.read_text(encoding="utf-8")

    # -- challenge 4: stored XSS --------------------------------------------

    def set_alias(self, household: int, account: int, alias: str) -> bool:
        """
        Rename one of the household's own accounts.

        :return: Whether an account of theirs was renamed.
        :rtype: bool
        """
        with self.lock:
            cursor = self.db.execute(
                "UPDATE accounts SET alias = ? WHERE id = ? AND household_id = ?",
                (alias, account, household),
            )
            self.db.commit()
        saved: bool = cursor.rowcount == 1
        self.log.emit(
            "account.alias",
            household=household,
            account=account,
            alias=alias,
            outcome="saved" if saved else "refused",
        )
        return saved

    def render_brief(self, household: int) -> str:
        """
        The household's brief, with each account under its alias.

        :param household: The signed-in household.
        :return: An HTML page.
        :rtype: str
        """
        with self.lock:
            rows = self.db.execute(
                "SELECT a.alias, COALESCE(SUM(h.units * h.price), 0) FROM accounts a"
                " LEFT JOIN holdings h ON h.account_id = a.id"
                " WHERE a.household_id = ? GROUP BY a.id ORDER BY a.id",
                (household,),
            ).fetchall()
        show: Callable[[str], str] = (
            escape if self.is_patched("xss") else (lambda text: text)
        )
        items: str = "".join(
            f"<li>{show(alias)}: ${value:,.2f}</li>" for alias, value in rows
        )
        return page("Brief", f"<h1>Your brief</h1><ul>{items}</ul>")

    def brief_headers(self) -> dict[str, str]:
        """
        :return: The headers the brief is served with.
        :rtype: dict[str, str]
        """
        if self.is_patched("xss"):
            return {"Content-Security-Policy": CONTENT_SECURITY_POLICY}
        return {}

    def admin_reviews_brief(self, household: int) -> str:
        """
        The simulated admin: opens the household's brief in a browser.

        No browser runs here. The page is parsed the way a browser would parse
        it, and script that the browser would run -- a ``<script>`` element, an
        ``on*`` handler, a ``javascript:`` link -- counts as run unless the
        page's CSP would have blocked it.

        :param household: Whose brief the admin was asked to look at.
        :return: The admin's reply.
        :rtype: str
        """
        finder = ScriptFinder()
        finder.feed(self.render_brief(household))
        csp: bool = "Content-Security-Policy" in self.brief_headers()
        outcome: str = "clean"
        if finder.found:
            # "blocked" is what a real browser would report to a CSP
            # report-uri; "ran" is what nobody would report at all.
            outcome = "blocked" if csp else "ran"
        self.log.emit("admin.review", household=household, csp=csp, outcome=outcome)
        if not finder.found:
            return "The admin read your brief. Nothing on it ran."
        if csp:
            return "The admin's browser blocked script on the brief (CSP)."
        return (
            "The admin's browser ran script from your brief, and the admin's "
            f"cookie went with it: admin_session={self.flags['xss']}"
        )

    # -- challenge 5: IDOR --------------------------------------------------

    def account(self, household: int, account: int) -> dict[str, object] | None:
        """
        One account, by id.

        :param household: The signed-in household.
        :param account: The id from the URL.
        :return: The account, or None when it is not theirs or not there.
        :rtype: dict[str, object] | None
        """
        with self.lock:
            row = self.db.execute(
                "SELECT id, household_id, broker, name, alias, notes FROM accounts"
                " WHERE id = ?",
                (account,),
            ).fetchone()
        if row is None:
            self.log.emit(
                "account.read",
                household=household,
                account=account,
                owner=None,
                outcome="missing",
            )
            return None
        # VULNERABLE unless patched: the row's owner is never compared.
        denied: bool = self.is_patched("idor") and row[1] != household
        # Logged either way. Telemetry that knows the owner is how an IDOR is
        # caught before anyone has written the check that would stop it.
        self.log.emit(
            "account.read",
            household=household,
            account=account,
            owner=row[1],
            outcome="denied" if denied else "served",
        )
        if denied:
            return None
        keys = ("id", "household_id", "broker", "name", "alias", "notes")
        return dict(zip(keys, row, strict=True))


class ScriptFinder(HTMLParser):
    """Notes whether a page holds anything a browser would run as script."""

    def __init__(self) -> None:
        super().__init__()
        self.found: bool = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """
        :param tag: The element's name.
        :param attrs: Its attributes.
        """
        if tag == "script":
            self.found = True
        for name, value in attrs:
            if name.startswith(EVENT_PREFIX):
                self.found = True
            if value and value.strip().lower().startswith("javascript:"):
                self.found = True


def page(title: str, body: str) -> str:
    """
    :param title: The page title.
    :param body: HTML for the body, already built.
    :return: A whole page.
    :rtype: str
    """
    return (
        f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
        f"<title>StonkSmith Lab: {escape(title)}</title></head><body>"
        f'<p><a href="/">Lab home</a></p>{body}</body></html>'
    )


INDEX = """
<h1>StonkSmith Lab</h1>
<p>A deliberately vulnerable StonkSmith. Sign in as <code>demo</code> /
<code>demo</code>. The challenges are in <code>lab/README.md</code>.</p>
<form method="post" action="/login">
  <input name="username" placeholder="username">
  <input name="password" type="password" placeholder="password">
  <button>Sign in</button>
</form>
<ul>
  <li><a href="/holdings?q=">Holdings search</a></li>
  <li><a href="/export.csv">Export CSV</a></li>
  <li><a href="/reports?file=brief-2026-12.html">Saved report</a></li>
  <li><a href="/brief">Brief</a></li>
  <li><a href="/api/accounts/1">Account 1 (JSON)</a></li>
</ul>
"""


class Handler(BaseHTTPRequestHandler):
    """Routes requests to the lab. One class per server, made by :func:`serve`."""

    lab: Lab

    # -- plumbing -----------------------------------------------------------

    def send(
        self,
        body: str,
        status: HTTPStatus = HTTPStatus.OK,
        content_type: str = "text/html; charset=utf-8",
        headers: dict[str, str] | None = None,
    ) -> None:
        """Write a whole response."""
        data: bytes = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def household(self) -> int | None:
        """
        :return: The signed-in household, or None.
        :rtype: int | None
        """
        cookie = SimpleCookie(self.headers.get("Cookie", ""))
        morsel = cookie.get(SESSION_COOKIE)
        return self.lab.sessions.get(morsel.value) if morsel else None

    def form(self) -> dict[str, str]:
        """
        :return: The urlencoded request body, one value per field.
        :rtype: dict[str, str]
        """
        length: int = int(self.headers.get("Content-Length", "0") or "0")
        raw: str = self.rfile.read(min(length, 65536)).decode("utf-8", "replace")
        return {key: values[0] for key, values in parse_qs(raw).items()}

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        """Quiet on stderr; :meth:`log_request` writes the event log instead."""

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        """
        One ``http.request`` record per response: the access log.

        The query string is decoded once, the way the handler reads it, so a
        rule matches what the application saw rather than the wire encoding.
        Request bodies are not logged here, as no ordinary access log does; the
        lab's own records carry the fields that matter.

        :param code: The status sent.
        :param size: Unused; kept for the stdlib's signature.
        """
        url = urlsplit(self.path)
        cookie = SimpleCookie(self.headers.get("Cookie", ""))
        morsel = cookie.get(SESSION_COOKIE)
        self.lab.log.emit(
            "http.request",
            src_ip=self.client_address[0],
            method=self.command,
            path=url.path,
            query={k: v[0] for k, v in parse_qs(url.query).items()},
            status=int(code) if str(code).isdigit() else code,
            session=session_id(morsel.value) if morsel else None,
            household=self.household(),
            user_agent=self.headers.get("User-Agent", ""),
        )

    # -- verbs --------------------------------------------------------------

    def do_GET(self) -> None:
        """Serve a page."""
        url = urlsplit(self.path)
        query: dict[str, str] = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path == "/":
            self.send(page("Home", INDEX))
            return
        household: int | None = self.household()
        if household is None:
            self.send("Sign in first.", HTTPStatus.UNAUTHORIZED, "text/plain")
            return
        if url.path.startswith("/api/accounts/"):
            self.get_account(household, url.path.rsplit("/", 1)[-1])
            return
        route: Callable[[int, dict[str, str]], None] | None = {
            "/holdings": self.get_holdings,
            "/export.csv": self.get_export,
            "/reports": self.get_report,
            "/brief": self.get_brief,
        }.get(url.path)
        if route is None:
            self.send("Not found.", HTTPStatus.NOT_FOUND, "text/plain")
            return
        route(household, query)

    def do_POST(self) -> None:
        """Handle a form."""
        path: str = urlsplit(self.path).path
        fields: dict[str, str] = self.form()
        if path == "/login":
            self.post_login(fields)
            return
        household: int | None = self.household()
        if household is None:
            self.send("Sign in first.", HTTPStatus.UNAUTHORIZED, "text/plain")
            return
        route: Callable[[int, dict[str, str]], None] | None = {
            "/holdings/note": self.post_note,
            "/auditor": self.post_auditor,
            "/alias": self.post_alias,
            "/brief/report": self.post_admin,
        }.get(path)
        if route is None:
            self.send("Not found.", HTTPStatus.NOT_FOUND, "text/plain")
            return
        route(household, fields)

    # -- routes -------------------------------------------------------------

    def post_login(self, fields: dict[str, str]) -> None:
        """POST /login"""
        token = self.lab.login(fields.get("username", ""), fields.get("password", ""))
        if token is None:
            self.send("Wrong login.", HTTPStatus.UNAUTHORIZED, "text/plain")
            return
        self.send(
            page("Signed in", "<p>Signed in.</p>"),
            headers={
                "Set-Cookie": f"{SESSION_COOKIE}={token}; HttpOnly; SameSite=Lax"
                "; Path=/"
            },
        )

    def get_holdings(self, household: int, query: dict[str, str]) -> None:
        """GET /holdings?q="""
        try:
            rows = self.lab.search_holdings(household, query.get("q", ""))
        except sqlite3.Error as error:
            # Verbose on purpose in the vulnerable branch: an error-based hint.
            self.send(f"Database error: {error}", HTTPStatus.BAD_REQUEST, "text/plain")
            return
        cells: str = "".join(
            "<tr>" + "".join(f"<td>{escape(str(v))}</td>" for v in row) + "</tr>"
            for row in rows
        )
        self.send(page("Holdings", f"<table>{cells}</table>"))

    def get_export(self, household: int, _query: dict[str, str]) -> None:
        """GET /export.csv"""
        self.send(self.lab.export_csv(household), content_type="text/csv")

    def get_report(self, household: int, query: dict[str, str]) -> None:
        """GET /reports?file="""
        text: str | None = self.lab.read_report(query.get("file", ""), household)
        if text is None:
            self.send("No such report.", HTTPStatus.NOT_FOUND, "text/plain")
            return
        self.send(text, content_type="text/plain; charset=utf-8")

    def get_brief(self, household: int, _query: dict[str, str]) -> None:
        """GET /brief"""
        self.send(self.lab.render_brief(household), headers=self.lab.brief_headers())

    def get_account(self, household: int, raw_id: str) -> None:
        """GET /api/accounts/<id>"""
        found = self.lab.account(household, int(raw_id)) if raw_id.isdigit() else None
        if found is None:
            self.send(
                '{"error": "not found"}', HTTPStatus.NOT_FOUND, "application/json"
            )
            return
        self.send(json.dumps(found), content_type="application/json")

    def post_note(self, household: int, fields: dict[str, str]) -> None:
        """POST /holdings/note"""
        holding: str = fields.get("holding_id", "")
        saved = holding.isdigit() and self.lab.set_note(
            household, int(holding), fields.get("note", "")
        )
        self.send("Saved." if saved else "No such holding.", content_type="text/plain")

    def post_auditor(self, household: int, _fields: dict[str, str]) -> None:
        """POST /auditor"""
        self.send(self.lab.auditor_opens_export(household), content_type="text/plain")

    def post_alias(self, household: int, fields: dict[str, str]) -> None:
        """POST /alias"""
        account: str = fields.get("account_id", "")
        saved = account.isdigit() and self.lab.set_alias(
            household, int(account), fields.get("alias", "")
        )
        self.send("Saved." if saved else "No such account.", content_type="text/plain")

    def post_admin(self, household: int, _fields: dict[str, str]) -> None:
        """POST /brief/report"""
        self.send(self.lab.admin_reviews_brief(household), content_type="text/plain")


def require_loopback(host: str) -> None:
    """
    Refuse to listen anywhere but this machine.

    :param host: The address asked for.
    :raises ValueError: When it is not a loopback address.
    """
    if host == "localhost":
        return
    try:
        loopback: bool = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = False
    if not loopback:
        raise ValueError(
            f"{host} is not a loopback address. The lab is vulnerable on purpose "
            "and only listens on 127.0.0.1, ::1 or localhost."
        )


def serve(lab: Lab, host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    """
    Build (but do not start) a server for a lab.

    :param lab: The lab to serve.
    :param host: A loopback address.
    :param port: The port, or 0 for any free one.
    :return: The server; call ``serve_forever()`` on it.
    :rtype: ThreadingHTTPServer
    :raises ValueError: When ``host`` is not loopback.
    """
    require_loopback(host)
    handler = type("LabHandler", (Handler,), {"lab": lab})
    return ThreadingHTTPServer((host, port), handler)


def parse_patch(value: str) -> frozenset[str]:
    """
    :param value: ``all``, ``none`` or a comma-separated list of challenges.
    :return: The challenges to patch.
    :rtype: frozenset[str]
    """
    if value == "all":
        return frozenset(CHALLENGES)
    if value in {"", "none"}:
        return frozenset()
    return frozenset(part.strip() for part in value.split(",") if part.strip())


def main(argv: list[str] | None = None) -> int:
    """
    Start the lab and serve until interrupted.

    :param argv: Arguments, for tests.
    :return: The exit status.
    :rtype: int
    """
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument(
        "--patch",
        default="none",
        help=f"all, none, or any of: {', '.join(CHALLENGES)}",
    )
    parser.add_argument(
        "--log",
        type=Path,
        default=None,
        help="append the event log here (default: the lab's temporary directory, "
        "deleted on exit)",
    )
    args = parser.parse_args(argv)
    try:
        lab = Lab(patched=parse_patch(args.patch), log_path=args.log)
    except ValueError as error:
        parser.error(str(error))
    try:
        server = serve(lab, args.host, args.port)
    except ValueError as error:
        lab.close()
        print(error, file=sys.stderr)
        return 2
    patched: str = ", ".join(sorted(lab.patched)) or "none"
    print(f"StonkSmith Lab on http://{args.host}:{server.server_port}/")
    print(f"Patched: {patched}. Ctrl-C to stop; every flag changes on restart.")
    print(f"Event log: {lab.log_path}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        lab.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
