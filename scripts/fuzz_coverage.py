"""Coverage-guided fuzzing of everything that parses input from off the machine.

The companion to ``fuzz_parsers.py``. That one is a seeded mutation fuzzer: it
breaks known-good fixtures at random and never learns which breakages reached
new code. This one runs each target under Atheris, Google's libFuzzer engine for
Python, which instruments the bytecode, keeps every input that reached a branch
no earlier input reached, and mutates those. It goes deeper for the same budget,
and it is how the Monarch MCP client, the backup reader and the alert state file
were tested, none of which existed when the first fuzzer was written.

Every target states its contract the same way: the exceptions it is allowed to
raise, and an oracle over what it returns. An escape from either is a crash, and
libFuzzer writes the input that caused it to ``crash-<sha1>`` so it replays:

    uv run --with atheris python scripts/fuzz_coverage.py --list
    uv run --with atheris python scripts/fuzz_coverage.py mcp.tool_payload \\
        -runs=200000
    uv run --with atheris python scripts/fuzz_coverage.py mcp.tool_payload \\
        crash-<sha1>                # replay one input

Everything after the target name goes to libFuzzer unchanged (``-runs``,
``-max_total_time``, ``-max_len``, ``-seed``, corpus directories). With no corpus
directory named, a private temporary one is seeded from the synthetic fixtures
under ``tests/`` and removed afterwards. Nothing touches the network: the MCP
targets answer from an ``httpx.MockTransport`` the fuzzer drives.

Atheris is deliberately not a project dependency. It is a native extension that
ships wheels for a narrower set of platforms than the rest of the lock, and no
gate runs it; ``--with`` puts it in a throwaway environment for the run.
"""

import contextlib
import dataclasses
import datetime as dt
import gzip
import io
import json
import math
import shutil
import sqlite3
import sys
import tarfile
import tempfile
import warnings
from collections.abc import Callable
from pathlib import Path
from typing import Any

import atheris  # type: ignore[import-not-found]

with atheris.instrument_imports(include=["stonksmith"]):
    import httpx

    from stonksmith.brokers.monarch.broker import MonarchBroker
    from stonksmith.etc import alerts, backup, brief, mcp_client
    from stonksmith.helpers import ally, dfas, normalize, quotes, tsp
    from stonksmith.modules import monarch_module

from bs4 import BeautifulSoup

TESTS = Path(__file__).resolve().parent.parent / "tests"

#: Keys the JSON-shaped targets read. Drawing dictionary keys from here, rather
#: than from random bytes, is what lets the fuzzer reach the second level of a
#: payload at all; libFuzzer's own dictionary support does the same for text.
VOCABULARY: tuple[str, ...] = (
    "id", "jsonrpc", "result", "error", "message", "content", "type", "text",
    "structuredContent", "isError", "connections", "accounts", "account_id",
    "institution", "institution_name", "last_synced_at", "needs_reconnect",
    "sync_disabled", "next_offset", "investments", "account_holdings", "price",
    "quantity", "value", "ticker", "name", "balance", "authorization_servers",
    "issuer", "registration_endpoint", "authorization_endpoint", "token_endpoint",
    "code_challenge_methods_supported", "scopes_supported", "resource",
    "access_token", "refresh_token", "expires_in", "expires_at", "client_id",
    "redirect_uri", "format", "created", "files", "sha256", "bytes", "version",
    "totals", "holdings", "broker", "account_key", "symbol", "units", "USD",
)  # fmt: skip

#: Leaves that have broken parsers before: overflow, non-finite, wrong type.
STRINGS: tuple[str, ...] = (
    "", "S256", "https://a.example/mcp", "http://a.example/", "https://a.example",
    "2026-12-01", "2026-12-01T00:00:00Z", "2999-01-01T00:00:00Z", "yesterday",
    "NaN", "inf", "-inf", "1e400", "9" * 400, "1,234.56", "$12.00", "(5.00)",
    '{"result": "{}"}', "Bearer resource_metadata=", "text",
    # One id, so that records generated apart can still refer to each other:
    # a connection's account_id meeting an account's id is what the Monarch
    # sync joins on, and two random strings almost never agree.
    "A-1",
    # Deep enough to exhaust the C JSON decoder's stack guard, which on 3.14 is
    # a stack size rather than the recursion limit; a thousand is not enough.
    "[" * 200_000,
)  # fmt: skip


@dataclasses.dataclass(frozen=True)
class Target:
    """One function under test and the promise it makes about failing."""

    call: Callable[[atheris.FuzzedDataProvider], Any]
    allowed: tuple[type[BaseException], ...] = ()
    #: Raises Broken when a result breaks the contract.
    oracle: Callable[[Any], None] | None = None
    #: Fixture files that seed the corpus, read as UTF-8 text.
    seeds: tuple[str, ...] = ()
    #: Seeds built in code, for targets whose inputs are not fixture files.
    built: Callable[[], list[bytes]] | None = None


class Broken(Exception):
    """A result that returned normally and still broke its contract."""


def require(holds: bool, why: str) -> None:
    """
    The oracle's one check. Not ``assert``, which ``python -O`` strips: a
    harness that stops checking under an optimisation flag reports no findings
    because it is no longer looking.
    :param holds: The property
    :param why: What it means when it does not
    :raises Broken: When it does not
    """

    if not holds:
        raise Broken(why)


def value(fdp: atheris.FuzzedDataProvider, depth: int = 0) -> Any:
    """
    A JSON-shaped value driven entirely by the fuzzer's bytes.
    :param fdp: The fuzzer's input
    :param depth: How deep this value already sits
    :return: None, a bool, number, string, list or dict
    :rtype: Any
    """

    kind: int = fdp.ConsumeIntInRange(0, 9 if depth < 4 else 6)

    match kind:
        case 0:
            return None
        case 1:
            return fdp.ConsumeBool()
        case 2:
            return fdp.ConsumeInt(8)
        case 3:
            return fdp.ConsumeRegularFloat()
        case 4:
            return fdp.PickValueInList([math.nan, math.inf, -math.inf, 1e308, 2**70])
        case 5:
            return fdp.PickValueInList(list(STRINGS))
        case 6:
            return fdp.ConsumeUnicodeNoSurrogates(fdp.ConsumeIntInRange(0, 24))
        case 7:
            return [value(fdp, depth + 1) for _ in range(fdp.ConsumeIntInRange(0, 4))]
        case _:
            return {
                fdp.PickValueInList(list(VOCABULARY)): value(fdp, depth + 1)
                for _ in range(fdp.ConsumeIntInRange(0, 6))
            }


def record(fdp: atheris.FuzzedDataProvider) -> dict[str, Any]:
    """
    :return: A dictionary whose keys the targets read
    :rtype: dict[str, Any]
    """

    return {
        fdp.PickValueInList(list(VOCABULARY)): value(fdp, 1)
        for _ in range(fdp.ConsumeIntInRange(0, 8))
    }


def records(fdp: atheris.FuzzedDataProvider) -> list[dict[str, Any]]:
    """
    :return: A list of records, as the Monarch broker filters them to
    :rtype: list[dict[str, Any]]
    """

    return [record(fdp) for _ in range(fdp.ConsumeIntInRange(0, 4))]


def _text(fdp: atheris.FuzzedDataProvider) -> str:
    """
    The rest of the input as text, or now and then one of the leaves above.

    Read as UTF-8 rather than through ``ConsumeUnicode``, which spends the first
    byte choosing an encoding and so garbles every seed: the fixtures would
    reach the parsers as noise. An input that starts with a zero byte picks a
    leaf instead, which is how the deep-nesting one -- far longer than any
    input libFuzzer grows to -- gets tried at all.
    """

    raw: bytes = fdp.ConsumeBytes(fdp.remaining_bytes())

    if len(raw) > 1 and raw[0] == 0:
        return STRINGS[raw[1] % len(STRINGS)]

    return raw.decode("utf-8", errors="replace")


def finite(result: Any) -> None:
    """The quiet failure: a number that is not a number, anywhere in a result."""

    if isinstance(result, float):
        require(math.isfinite(result), f"non-finite value {result!r}")

    elif isinstance(result, dict):
        for item in result.values():
            finite(item)

    elif isinstance(result, list | tuple):
        for item in result:
            finite(item)

    elif dataclasses.is_dataclass(result) and not isinstance(result, type):
        for field in dataclasses.fields(result):
            finite(getattr(result, field.name))


# --- The Monarch MCP client -------------------------------------------------


def parse_rpc(fdp: atheris.FuzzedDataProvider) -> Any:
    kind: str = fdp.PickValueInList(
        ["application/json", "text/event-stream", "text/event-stream; charset=utf-8"]
    )
    response = httpx.Response(
        status_code=fdp.PickValueInList([200, 200, 202, 400, 500]),
        headers={"content-type": kind},
        content=_text(fdp).encode(),
    )

    return mcp_client.parse_rpc(response=response, request_id=1)


def tool_payload(fdp: atheris.FuzzedDataProvider) -> Any:
    result: dict[str, Any] = record(fdp)

    if fdp.ConsumeBool():
        result["content"] = [{"type": "text", "text": _text(fdp)}]

    return mcp_client.tool_payload(result=result)


def oauth_state(fdp: atheris.FuzzedDataProvider) -> Any:
    text: str = json.dumps(record(fdp)) if fdp.ConsumeBool() else _text(fdp)
    state = mcp_client.OAuthState.from_json(text)

    # A state that loaded is one a later run will use: every field has to be the
    # type the client compares and sends.
    for field in dataclasses.fields(state):
        expected: type = float if field.name == "expires_at" else str
        require(isinstance(getattr(state, field.name), expected), field.name)

    state.expired(now=fdp.ConsumeRegularFloat())

    return state


def metadata_url(fdp: atheris.FuzzedDataProvider) -> Any:
    found = mcp_client.resource_metadata_url(fdp.ConsumeUnicodeNoSurrogates(512))
    require(
        found is None or isinstance(found, str),
        "not a string or None",
    )

    return found


RESOURCE = "https://mcp.example/mcp"


def discover(fdp: atheris.FuzzedDataProvider) -> Any:
    """The OAuth discovery dance, against a server the fuzzer plays."""

    challenge: str = fdp.PickValueInList(
        [
            "",
            (
                'Bearer resource_metadata="https://mcp.example/.well-known/'
                'oauth-protected-resource/mcp"'
            ),
            "Bearer resource_metadata=http://evil.example/",
            fdp.ConsumeUnicodeNoSurrogates(64),
        ]
    )
    documents: list[Any] = [value(fdp) for _ in range(3)]

    # Two of the documents are made close enough to valid that the fuzzer can
    # get past the first refusal; the third stays wholly the fuzzer's.
    if fdp.ConsumeBool() and isinstance(documents[0], dict):
        documents[0].setdefault("resource", RESOURCE)
        documents[0].setdefault("authorization_servers", ["https://auth.example"])

    if fdp.ConsumeBool() and isinstance(documents[1], dict):
        documents[1].setdefault("issuer", "https://auth.example")
        documents[1].setdefault(
            "registration_endpoint", "https://auth.example/register"
        )
        documents[1].setdefault("code_challenge_methods_supported", ["S256"])

    def answer(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            # Bytes, as a header arrives off the wire: httpx refuses to encode
            # a str header that is not ASCII, which a server is free to send.
            return httpx.Response(401, headers={"www-authenticate": challenge.encode()})

        body: Any = (
            documents[0]
            if "protected-resource" in request.url.path
            else (
                documents[1]
                if "authorization-server" in request.url.path
                else documents[2]
            )
        )
        # json.dumps, not httpx's json=: a server can send NaN, which Python's
        # json reads back, and httpx refuses to encode.
        return httpx.Response(
            200,
            content=json.dumps(body).encode(),
            headers={"content-type": "application/json"},
        )

    with httpx.Client(transport=httpx.MockTransport(answer)) as http:
        server = mcp_client.discover(http=http, resource=RESOURCE)

    for endpoint in (
        server.issuer,
        server.authorization_endpoint,
        server.token_endpoint,
        server.registration_endpoint,
    ):
        require(endpoint.startswith("https://"), endpoint)

    return server


# --- The Monarch sync, after the broker has filtered to dictionaries ---------

NOW = dt.datetime(2026, 12, 8, 12, tzinfo=dt.UTC)
MAX_AGE = 3


def monarch_sync(fdp: atheris.FuzzedDataProvider) -> Any:
    """
    Everything ``MonarchModule.on_login`` runs outside its ``try``: whatever
    raises here takes the run down part-way through writing.
    """

    health = monarch_module.sync_times(connections=records(fdp))
    accounts = records(fdp)
    wanted = [str(account.get("name") or "") for account in accounts]
    allow_stale: bool = fdp.ConsumeBool()
    rows, _ = monarch_module.select_accounts(
        wanted,
        accounts,
        health,
        now=NOW,
        max_age_days=MAX_AGE,
        allow_stale=allow_stale,
    )
    investments = records(fdp)

    for row in rows:
        synced: str | None = row["synced"]

        # The module's whole job: nothing is recorded as current that is not.
        if not allow_stale:
            require(synced is not None, "recorded without a sync time")
            age: int = (NOW.date() - dt.date.fromisoformat(synced)).days
            require(-1 <= age <= MAX_AGE, f"recorded a sync {age} days old")

        holdings = monarch_module.account_holdings(
            investments, str(row.get("id") or "")
        )
        finite(holdings)
        monarch_module.MonarchModule.identity(row=row)
        finite(normalize.to_amount(row.get("balance")))

    return rows


class _Scripted:
    """An MCP client whose every tool call answers with the fuzzer's next value."""

    def __init__(self, fdp: atheris.FuzzedDataProvider) -> None:
        self.fdp = fdp

    def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        del name, arguments
        return value(self.fdp)


def monarch_fetch(fdp: atheris.FuzzedDataProvider) -> Any:
    """
    The broker's three reads, which turn a tool's answer into the lists of
    dictionaries the module trusts. ``on_login`` does wrap them in a ``try``,
    but a TypeError there still fails every account over one field.
    """

    broker = MonarchBroker()
    broker.client = _Scripted(fdp)
    found: list[Any] = [
        broker.fetch_connections(),
        broker.fetch_accounts(names=["A"]),
        broker.fetch_investments(names=["A"]),
    ]

    for listed in found:
        require(isinstance(listed, list), "a read that is not a list")
        require(all(isinstance(entry, dict) for entry in listed), "a non-dict")

    return found


# --- The morning brief's own state --------------------------------------------


def brief_baseline(fdp: atheris.FuzzedDataProvider) -> Any:
    """
    The last brief's baseline. Written by StonkSmith and owner-only, but read
    with a promise: every failure answers None, so the morning still renders.
    """

    path: Path = _STATE_DIR / "baseline.json"
    stored: Any = record(fdp)

    if fdp.ConsumeBool():
        stored["version"] = brief.BASELINE_VERSION

    path.write_text(json.dumps(stored), encoding="utf-8")
    found = brief.read_baseline(path=path)

    if found is not None:
        finite(found.totals)
        finite([(mark.value, mark.units) for mark in found.holdings.values()])

    return found


# --- Backups -----------------------------------------------------------------


def _tarball(members: dict[str, bytes]) -> bytes:
    out = io.BytesIO()

    with tarfile.open(fileobj=out, mode="w") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))

    return out.getvalue()


def _backup_seeds() -> list[bytes]:
    """A real archive, as ``pack`` writes it, ungzipped so the fuzzer sees tar."""

    database = sqlite3.connect(":memory:")
    database.execute("CREATE TABLE t (x)")
    database.execute("INSERT INTO t VALUES (1)")
    image: bytes = database.serialize()
    database.close()

    packed: bytes = backup.pack(
        members={"workspaces/default/demo.db": image, "stonksmith.conf": b"[A]\n"},
        created=NOW,
        skipped=[],
    )

    return [gzip.decompress(packed)]


def backup_unpack(fdp: atheris.FuzzedDataProvider) -> Any:
    """
    A decrypted archive. Anyone can make one: an age recipient is a public key,
    so a planted file in the backup directory is in scope.
    """

    blob: bytes = gzip.compress(fdp.ConsumeBytes(fdp.remaining_bytes()), mtime=0)
    members, manifest = backup.unpack(blob=blob)
    backup._stamp(manifest=manifest)  # noqa: SLF001 -- the restore path

    with tempfile.TemporaryDirectory() as empty:
        backup.check(members=members, workspaces=Path(empty))

    return members


# --- Alerts ------------------------------------------------------------------

_STATE_DIR = Path(tempfile.mkdtemp(prefix="fuzz-alerts-"))


def alert_state(fdp: atheris.FuzzedDataProvider) -> Any:
    path: Path = _STATE_DIR / "alerts.json"
    path.write_text(_text(fdp), encoding="utf-8")
    state = alerts._read_state(path=path)  # noqa: SLF001 -- what a run reads

    for keys in state.values():
        require(
            all(isinstance(day, str) for day in keys.values()),
            "a posted day that is not a string",
        )

    return state


# --- The text parsers fuzz_parsers.py already covers, now coverage-guided ------


def _chart_seed() -> list[bytes]:
    return [
        json.dumps(
            {
                "chart": {
                    "result": [
                        {
                            "meta": {"gmtoffset": -18000},
                            "timestamp": [1700000000, 1700086400],
                            "indicators": {"quote": [{"close": [10.0, None]}]},
                            "events": {"dividends": {"1700000000": {"amount": 0.5}}},
                        }
                    ],
                    "error": None,
                }
            }
        ).encode()
    ]


QUOTES = (quotes.QuotesUnavailable,)
STATEMENTS = (
    "tsp_statement.txt",
    "tsp_statement_multifund.txt",
    "tsp_statement_transfer.txt",
)

TARGETS: dict[str, Target] = {
    "mcp.parse_rpc": Target(parse_rpc, (mcp_client.McpError,)),
    "mcp.tool_payload": Target(tool_payload, (mcp_client.McpError,)),
    "mcp.oauth_state": Target(oauth_state, (mcp_client.SignInRequired,)),
    "mcp.resource_metadata_url": Target(metadata_url),
    "mcp.discover": Target(discover, (mcp_client.McpError,)),
    "monarch.sync": Target(monarch_sync),
    "monarch.fetch": Target(monarch_fetch),
    "brief.read_baseline": Target(brief_baseline),
    "backup.unpack": Target(backup_unpack, (backup.BackupError,), built=_backup_seeds),
    "alerts.read_state": Target(alert_state),
    "quotes.daily_closes": Target(
        lambda f: quotes.daily_closes(_text(f)), QUOTES, finite, built=_chart_seed
    ),
    "quotes.dividend_events": Target(
        lambda f: quotes.dividend_events(_text(f)), QUOTES, finite, built=_chart_seed
    ),
    "normalize.to_amount": Target(
        lambda f: normalize.to_amount(_text(f)), oracle=finite
    ),
    "normalize.to_iso_date": Target(lambda f: normalize.to_iso_date(_text(f))),
    "tsp.fund_prices": Target(
        lambda f: tsp.fund_prices(_text(f)), oracle=finite, seeds=("tsp_prices.csv",)
    ),
    "tsp.statement": Target(
        lambda f: (
            tsp.statement_period(text := _text(f)),
            tsp.statement_funds(text),
            tsp.sole_position(text),
            tsp.employer_total(text),
        ),
        oracle=finite,
        seeds=STATEMENTS,
    ),
    "dfas.basic_pay_table": Target(
        lambda f: dfas.basic_pay_table(_text(f)),
        oracle=finite,
        seeds=("dfas_basic_pay_wo.html",),
    ),
    "ally.holdings": Target(
        lambda f: ally.holdings(BeautifulSoup(_text(f), "html.parser")),
        oracle=finite,
        seeds=("ally_holdings.html",),
    ),
}


def harness(target: Target) -> Callable[[bytes], None]:
    """
    :param target: What to fuzz
    :return: The callback libFuzzer calls once per input
    :rtype: Callable[[bytes], None]
    """

    def one(data: bytes) -> None:
        fdp = atheris.FuzzedDataProvider(data)

        try:
            result: Any = target.call(fdp)

        except target.allowed:
            return

        if target.oracle is not None:
            target.oracle(result)

    return one


def seed_corpus(target: Target, directory: Path) -> None:
    """Write the target's seeds where libFuzzer will read them first."""

    found: list[bytes] = [(TESTS / name).read_bytes() for name in target.seeds] + (
        target.built() if target.built else []
    )

    for number, seed in enumerate(found):
        (directory / f"seed-{number}").write_bytes(seed)


def main() -> int:
    """
    :return: libFuzzer's exit status; it exits the process itself on a crash
    :rtype: int
    """

    if len(sys.argv) < 2 or sys.argv[1] in {"-h", "--help", "--list"}:
        print(__doc__.split("\n\n", 1)[0])
        print("\ntargets:\n  " + "\n  ".join(TARGETS))
        return 0

    name: str = sys.argv[1]

    if name not in TARGETS:
        print(f"no target {name!r}; --list shows them", file=sys.stderr)
        return 2

    target: Target = TARGETS[name]
    passed: list[str] = sys.argv[2:]
    scratch: Path | None = None

    # A replay names a file; a campaign names directories, or nothing.
    if not any(Path(arg).exists() for arg in passed if not arg.startswith("-")):
        scratch = Path(tempfile.mkdtemp(prefix="fuzz-corpus-"))
        seed_corpus(target=target, directory=scratch)
        passed.append(str(scratch))

    # bs4 warns about markup that looks like a filename; that is the input.
    warnings.simplefilter("ignore")
    # json and the HTML parser recurse; libFuzzer must see a RecursionError the
    # way production would, not a crash of the interpreter itself.
    sys.setrecursionlimit(1000)

    try:
        atheris.Setup([sys.argv[0], *passed], harness(target=target))
        atheris.Fuzz()

    finally:
        if scratch is not None:
            shutil.rmtree(scratch, ignore_errors=True)
        with contextlib.suppress(OSError):
            shutil.rmtree(_STATE_DIR)

    return 0


if __name__ == "__main__":
    sys.exit(main())
