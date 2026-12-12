# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""
lab_detect.py: the blue team's side of the StonkSmith Lab.

Reads the lab's event log (one JSON object per line) and raises an alert for
each rule a record matches. Every challenge has two kinds of rule:

* an **attempt** rule, which fires on the attacker's input whether or not the
  fix is on -- someone tried, and that is worth knowing even when it failed;
* a **success** rule, which fires on an outcome only a working exploit
  produces -- data that should not have left, did.

Run against a patched lab, the attempt rules still fire and the success rules
go quiet. That difference is what lab/blue-team/ is about, and
tests/test_the_lab_raises_an_alert_for_each_exploit.py holds it.

The same rules are written as Sigma in lab/sigma/, so they can be carried to a
real SIEM. This file is the one the tests run, and they check the Sigma copies
agree with it.

Run it::

    uv run python lab/stonksmith_lab.py --log lab-events.jsonl
    uv run python lab/lab_detect.py lab-events.jsonl --follow

Only the Python standard library is used, like the lab itself.
"""

import argparse
import json
import re
import sys
import time
from collections import defaultdict, deque
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import TextIO

#: What a spreadsheet treats as the start of a formula (OWASP's list). The lab
#: has the same tuple; it is repeated so the detector reads no lab code.
FORMULA_LEADS: tuple[str, ...] = ("=", "+", "-", "@", "\t", "\r")

#: SQL that has no business in a ticker search: a quote, a comment, a statement
#: break, a UNION/SELECT, SQLite's catalogue, or a tautology like ``or 1=1``.
SQLI = re.compile(
    r"'|--|/\*|;|\b(union|select|sqlite_master|pragma|load_extension|randomblob)\b"
    r"|\bor\b\s+\S+\s*=",
    re.IGNORECASE,
)

#: A file name that tries to leave its directory: a parent step, an absolute
#: path, a backslash, a NUL, or an encoding left over after one decode.
TRAVERSAL = re.compile(r"\.\.|^[/\\]|\\|\x00|%2e|%2f|%5c|%00", re.IGNORECASE)

#: Markup or script in what should be a plain account name.
MARKUP = re.compile(r"<\s*[a-z/!]|\bon[a-z]+\s*=|javascript\s*:", re.IGNORECASE)

#: A note that is only a number, such as ``-5%`` or ``+1,200.50``. A spreadsheet
#: reads it as a value, not a formula, so it is not an attack.
PLAIN_NUMBER = re.compile(r"[-+]?\$?[\d,]*\.?\d+%?")

#: How many different accounts one session may ask for within
#: :data:`ENUMERATION_WINDOW` before it looks like counting. The demo household
#: has three, so an honest user stays under this.
ENUMERATION_THRESHOLD = 5
ENUMERATION_WINDOW = timedelta(minutes=5)

#: Order of severity, for sorting and for ``--min-level``.
LEVELS: tuple[str, ...] = ("low", "medium", "high", "critical")


@dataclass(frozen=True)
class Rule:
    """
    One detection.

    :param id: Stable id, such as ``LAB-SQLI-001``. Its Sigma copy is
        ``lab/sigma/<id lowercased>.yml``.
    :param title: What it means, in a line.
    :param level: One of :data:`LEVELS`.
    :param challenge: The lab challenge it watches.
    :param kind: ``attempt``, ``success``, or ``probe`` (recon that is not yet
        an attack).
    :param attack: MITRE ATT&CK technique ids.
    :param match: Whether a record matches. Stateless rules only; the one
        stateful rule lives in :class:`Detector`.
    :param evidence: The record field worth showing in the alert.
    """

    id: str
    title: str
    level: str
    challenge: str
    kind: str
    attack: tuple[str, ...]
    match: Callable[[dict], bool]
    evidence: str = ""


def query(record: dict, name: str) -> str:
    """
    :param record: An ``http.request`` record.
    :param name: A query-string parameter.
    :return: Its value, or an empty string.
    :rtype: str
    """
    value = (record.get("query") or {}).get(name, "")
    return value if isinstance(value, str) else ""


def is_request(record: dict, path: str) -> bool:
    """
    :return: Whether this is an access-log record for ``path``.
    :rtype: bool
    """
    return record.get("event") == "http.request" and record.get("path") == path


def is_formula(text: object) -> bool:
    """
    :param text: A note as saved.
    :return: Whether a spreadsheet would run it.
    :rtype: bool
    """
    return (
        isinstance(text, str)
        and text.startswith(FORMULA_LEADS)
        and not PLAIN_NUMBER.fullmatch(text)
    )


def other_household(record: dict) -> bool:
    """
    :param record: An ``account.read`` record.
    :return: Whether the account asked for belongs to someone else.
    :rtype: bool
    """
    owner = record.get("owner")
    return owner is not None and owner != record.get("household")


RULES: tuple[Rule, ...] = (
    Rule(
        "LAB-SQLI-001",
        "SQL syntax in the holdings search",
        "high",
        "sqli",
        "attempt",
        ("T1190",),
        lambda r: is_request(r, "/holdings") and bool(SQLI.search(query(r, "q"))),
        "query.q",
    ),
    Rule(
        "LAB-SQLI-002",
        "Holdings search broke the SQL parser",
        "medium",
        "sqli",
        "probe",
        ("T1190",),
        lambda r: r.get("event") == "search" and r.get("outcome") == "error",
        "error",
    ),
    Rule(
        "LAB-SQLI-003",
        "Holdings search returned rows that are not the household's holdings",
        "critical",
        "sqli",
        "success",
        ("T1190",),
        lambda r: r.get("event") == "search" and (r.get("foreign_rows") or 0) > 0,
        "query",
    ),
    Rule(
        "LAB-CSV-001",
        "Spreadsheet formula saved in a holding note",
        "high",
        "csv",
        "attempt",
        ("T1204.002",),
        lambda r: r.get("event") == "holding.note" and is_formula(r.get("note")),
        "note",
    ),
    Rule(
        "LAB-CSV-002",
        "Auditor opened an export with a live formula in it",
        "critical",
        "csv",
        "success",
        ("T1204.002",),
        lambda r: (
            r.get("event") == "auditor.review" and (r.get("live_formulas") or 0) > 0
        ),
        "live_formulas",
    ),
    Rule(
        "LAB-TRAV-001",
        "Path traversal sequence in a report name",
        "high",
        "traversal",
        "attempt",
        ("T1190",),
        lambda r: (
            is_request(r, "/reports") and bool(TRAVERSAL.search(query(r, "file")))
        ),
        "query.file",
    ),
    Rule(
        "LAB-TRAV-002",
        "A file outside reports/ was served",
        "critical",
        "traversal",
        "success",
        ("T1190",),
        lambda r: (
            r.get("event") == "report.read"
            and r.get("in_reports") is False
            and r.get("outcome") == "served"
        ),
        "resolved",
    ),
    Rule(
        "LAB-XSS-001",
        "Markup or script saved as an account alias",
        "high",
        "xss",
        "attempt",
        ("T1190",),
        lambda r: (
            r.get("event") == "account.alias"
            and bool(MARKUP.search(str(r.get("alias", ""))))
        ),
        "alias",
    ),
    Rule(
        "LAB-XSS-002",
        "Script ran in an admin's browser on a household's brief",
        "critical",
        "xss",
        "success",
        ("T1539",),
        lambda r: r.get("event") == "admin.review" and r.get("outcome") == "ran",
        "outcome",
    ),
    Rule(
        "LAB-IDOR-001",
        "Session asked for another household's account",
        "medium",
        "idor",
        "attempt",
        ("T1190",),
        lambda r: r.get("event") == "account.read" and other_household(r),
        "account",
    ),
    Rule(
        "LAB-IDOR-002",
        "Another household's account was served",
        "critical",
        "idor",
        "success",
        ("T1190",),
        lambda r: (
            r.get("event") == "account.read"
            and other_household(r)
            and r.get("outcome") == "served"
        ),
        "account",
    ),
)

#: The stateful rule: :class:`Detector` raises it, not a ``match``.
ENUMERATION = Rule(
    "LAB-IDOR-003",
    f"One session asked for {ENUMERATION_THRESHOLD}+ different accounts "
    f"within {int(ENUMERATION_WINDOW.total_seconds() // 60)} minutes",
    "medium",
    "idor",
    "probe",
    ("T1190",),
    lambda _r: False,
    "path",
)

ALL_RULES: tuple[Rule, ...] = (*RULES, ENUMERATION)


@dataclass(frozen=True)
class Alert:
    """
    One rule matching one record.

    :param rule: The rule.
    :param record: The record it matched.
    """

    rule: Rule
    record: dict

    def evidence(self) -> object:
        """
        :return: The value the rule points at, read through dotted names.
        :rtype: object
        """
        value: object = self.record
        for part in self.rule.evidence.split("."):
            value = value.get(part) if isinstance(value, dict) else None
        return value

    def line(self) -> str:
        """
        The alert as one line for a terminal.

        The evidence is attacker input, so it goes through ``repr`` and is cut
        short: a payload holding a newline or a terminal escape sequence cannot
        forge a second alert or repaint the analyst's screen.

        :return: The line.
        :rtype: str
        """
        r = self.record
        shown: str = repr(self.evidence())
        if len(shown) > 120:
            shown = shown[:117] + "..."
        who: str = f"household={r.get('household')}"
        if r.get("session"):
            who += f" session={r['session']}"
        return (
            f"{r.get('ts', '?')} {self.rule.level.upper():8} {self.rule.id} "
            f"{self.rule.title} [{who}] {self.rule.evidence}={shown}"
        )

    def as_json(self) -> str:
        """
        :return: The alert as one JSON object, for a pipeline.
        :rtype: str
        """
        return json.dumps(
            {
                "rule": self.rule.id,
                "title": self.rule.title,
                "level": self.rule.level,
                "challenge": self.rule.challenge,
                "kind": self.rule.kind,
                "attack": list(self.rule.attack),
                "record": self.record,
            },
            ensure_ascii=True,
        )


class Detector:
    """Feeds records through every rule, keeping what the stateful rule needs."""

    def __init__(self) -> None:
        # session -> (when, account path) for recent account reads.
        self.seen: dict[str, deque[tuple[datetime, str]]] = defaultdict(deque)
        # sessions already alerted for enumeration, so a scan is one alert.
        self.flagged: set[str] = set()

    def feed(self, record: dict) -> list[Alert]:
        """
        :param record: One event-log record.
        :return: Every alert it raises, in rule order.
        :rtype: list[Alert]
        """
        alerts: list[Alert] = [
            Alert(rule, record) for rule in RULES if rule.match(record)
        ]
        if self.enumerating(record):
            alerts.append(Alert(ENUMERATION, record))
        return alerts

    def enumerating(self, record: dict) -> bool:
        """
        :param record: One record.
        :return: Whether it tips its session over the enumeration threshold.
        :rtype: bool
        """
        path = record.get("path")
        session = record.get("session")
        if (
            record.get("event") != "http.request"
            or not isinstance(path, str)
            or not path.startswith("/api/accounts/")
            or not session
            or session in self.flagged
        ):
            return False
        try:
            when = datetime.fromisoformat(record["ts"])
        except KeyError, TypeError, ValueError:
            return False
        recent = self.seen[session]
        recent.append((when, path))
        while recent and when - recent[0][0] > ENUMERATION_WINDOW:
            recent.popleft()
        if len({p for _, p in recent}) >= ENUMERATION_THRESHOLD:
            self.flagged.add(session)
            return True
        return False


def records(lines: Iterable[str]) -> Iterator[dict]:
    """
    :param lines: Lines of an event log.
    :return: Each line that is a JSON object. A broken line is skipped, not
        fatal: a detector that one bad record can stop is a detector an attacker
        can stop.
    :rtype: Iterator[dict]
    """
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            yield record


def follow(stream: TextIO) -> Iterator[str]:
    """
    :param stream: An open log.
    :return: Every line in it, then each new line as it is written.
    :rtype: Iterator[str]
    """
    while True:
        line: str = stream.readline()
        if line:
            yield line
        else:
            time.sleep(0.25)


def main(argv: list[str] | None = None) -> int:
    """
    Read a log and print its alerts.

    :param argv: Arguments, for tests.
    :return: 1 when anything at or above ``--min-level`` fired, else 0, so a
        script can gate on it.
    :rtype: int
    """
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "log", type=Path, nargs="?", help="the lab's event log (its --log)"
    )
    parser.add_argument(
        "--follow", action="store_true", help="keep reading as the lab writes"
    )
    parser.add_argument("--json", action="store_true", help="one JSON alert a line")
    parser.add_argument("--min-level", choices=LEVELS, default="low")
    parser.add_argument("--rules", action="store_true", help="list the rules and exit")
    args = parser.parse_args(argv)
    if args.rules:
        for rule in ALL_RULES:
            print(
                f"{rule.id:13} {rule.level:8} {rule.kind:7} "
                f"{','.join(rule.attack):10} {rule.title}"
            )
        return 0
    if args.log is None:
        parser.error("the event log is required unless --rules is given")
    floor: int = LEVELS.index(args.min_level)
    detector = Detector()
    fired = False
    with args.log.open(encoding="utf-8") as stream:
        lines = follow(stream) if args.follow else stream
        try:
            for record in records(lines):
                for alert in detector.feed(record):
                    if LEVELS.index(alert.rule.level) < floor:
                        continue
                    fired = True
                    print(alert.as_json() if args.json else alert.line(), flush=True)
        except KeyboardInterrupt:
            pass
    return 1 if fired else 0


if __name__ == "__main__":
    sys.exit(main())
