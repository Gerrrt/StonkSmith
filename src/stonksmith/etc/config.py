"""
config.py: Module to control running configuration

Loading is lazy. Importing this module used to read, merge, and *write*
``~/.stonksmith/stonksmith.conf`` as a side effect, which meant importing any
part of StonkSmith mutated the user's home directory. The config is now read on
first use and cached.
"""

import ast
import configparser
import datetime as dt
import math
import re
import urllib.parse
from collections.abc import Callable, Container, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from stonksmith.etc.logger import stonksmith_logger
from stonksmith.etc.paths import etc_path, stonksmith_path

default_cfg_path: Path = etc_path / "stonksmith.conf"
user_cfg_path: Path = stonksmith_path / "stonksmith.conf"

DEFAULT_HOST_INFO_COLORS: tuple[str, ...] = ("green", "red", "yellow", "cyan")

#: Where TSP publishes the share price history. A static object on their CDN:
#: the date range parameters the site's own download form sends are ignored and
#: the response is byte-identical without them, so the bare URL is what actually
#: serves.
#: The expense ratio, in percent, above which the audit names a fund.
DEFAULT_FEE_FLAG: float = 0.25

#: The smallest loss, in dollars, the harvest report names.
DEFAULT_HARVEST_FLOOR: float = 100.0

DEFAULT_TSP_PRICE_URL = "https://www.tsp.gov/data/fund-price-history.csv"

#: Where DFAS publishes the military basic pay tables. The four grade families
#: hang off this as path segments -- see helpers.dfas.TABLE_PATHS -- so a move
#: only invalidates the base, which is what makes one overridable URL enough to
#: fix all four without a release.
#:
#: "MilitaryMembers" rather than "Military-Members": the hyphenated path is the
#: one DFAS published for years, and it now 301s here. Following the redirect
#: costs a round trip on every fetch and, more to the point, a redirect is a
#: courtesy that gets withdrawn -- the eventual 404 would arrive as "DFAS has no
#: pay table for your grade" rather than as a moved page.
DEFAULT_DFAS_PAY_URL = (
    "https://www.dfas.mil/MilitaryMembers/payentitlements/Pay-Tables/Basic-Pay/"
)

_config: configparser.ConfigParser | None = None

#: Set by a command that promises not to write the config. The backfill still happens,
#: in memory, so every getter sees the shipped defaults; only the write to the
#: operator's file is held back.
_writes_held: bool = False


def finite(text: str) -> float:
    """
    ``float()``, except that a number that is not a number is a ValueError.

    ``float()`` accepts "nan", "inf" and "-infinity", and anything too large
    for a double -- "1e400" -- overflows to inf rather than raising. None of
    those fail where they are read. NaN compares false against everything, so
    ``nan < 0`` lets it past a sign check, and from there it reaches every sum
    it joins: the mark is nan, the gain is nan, and the brief renders the word.

    Raising ValueError rather than returning None keeps every getter on the one
    path it already has for a typo, so a non-finite figure is refused, defaulted
    or reported exactly the way "abc" in the same place would be.
    :param text: The text to read as a number
    :return: The number, finite
    :rtype: float
    :raises ValueError: When the text is not a number, or not a finite one
    """

    value: float = float(text)

    if not math.isfinite(value):
        raise ValueError(f"not a finite number: {text!r}")

    return value


def hold_config_writes(held: bool = True) -> None:
    """
    Keep get_config() from writing backfilled options back to the file.

    For the read-only commands. Their promise is that running them changes
    nothing on disk, and the backfill was the one write a read of the config
    could cause -- one that also rewrites the file through configparser, which
    drops every comment the operator wrote in it.
    :param held: True to hold writes, False to allow them again
    """

    global _writes_held
    _writes_held = held


def get_config() -> configparser.ConfigParser:
    """
    Read the user config, backfilling any options missing from the shipped
    defaults. The result is cached for the life of the process.
    :return: The merged configuration
    """

    global _config

    if _config is not None:
        return _config

    # interpolation=None because a percent sign is a value here, not syntax.
    # ConfigParser's default BasicInterpolation reads "%" as the start of a
    # "%(name)s" reference and raises on anything else -- so a member who wrote
    # the obvious "member_contribution = 5%" got an InterpolationSyntaxError out
    # of a getter that strips a trailing "%" precisely because it expects one.
    # Nothing shipped uses interpolation, so there is nothing to lose by it.
    defaults = configparser.ConfigParser(interpolation=None)
    defaults.read(filenames=default_cfg_path)

    config = configparser.ConfigParser(interpolation=None)
    config.read(filenames=user_cfg_path)

    backfilled: list[str] = []

    for section in defaults.sections():
        if not config.has_section(section=section):
            config.add_section(section=section)

        for option in defaults.options(section=section):
            if not config.has_option(section=section, option=option):
                config.set(
                    section=section,
                    option=option,
                    value=defaults.get(section=section, option=option),
                )
                backfilled.append(option)

    # Only write when the file already exists: setup_tool() owns creating it, so
    # a missing file means the tool has not been set up yet and this must not be
    # the thing that creates it. Until then the merge stays purely in memory --
    # and stays quiet, since announcing writes that will not happen is noise on
    # every fresh install and in every test.
    if backfilled and user_cfg_path.exists() and not _writes_held:
        stonksmith_logger.highlight(
            msg=f"Adding missing option(s) to {user_cfg_path}: {', '.join(backfilled)}"
        )
        with user_cfg_path.open(mode="w") as f:
            config.write(fp=f)

    _config = config
    return config


def reset_config_cache() -> None:
    """
    Drop the cached config so the next read picks the file up again. Intended
    for tests and for callers that rewrite the file mid-process.
    """

    global _config
    _config = None


def get_workspace() -> str:
    """
    The active workspace name.
    :return: Workspace name, defaulting to "default"
    """

    return get_config().get(
        section="STONKSMITH", option="workspace", fallback="default"
    )


def get_audit_mode() -> bool:
    """
    Whether secrets may be partially revealed on screen.

    NOTE: must be read with getboolean, not get(). ConfigParser.get() returns
    raw strings, so the literal "False" in the shipped config is a truthy str
    and the check would be inverted.
    :return: True when audit mode is enabled
    """

    try:
        return get_config().getboolean(
            section="STONKSMITH", option="audit_mode", fallback=False
        )

    except ValueError:
        # Anything that is not a boolean is not permission to reveal a secret.
        # getboolean raises rather than falling back, so without this a typo
        # here takes down every command that displays a credential.
        return False


def get_reveal_chars() -> int:
    """
    How many leading characters of a secret audit mode may show.
    :return: A non-negative count
    """

    try:
        configured: int = get_config().getint(
            section="STONKSMITH", option="reveal_chars_of_pwd", fallback=0
        )

    except ValueError:
        # "False" is the shipped default and is not an int; reveal nothing.
        return 0

    # A negative is not a shorter prefix, it is a slice counted from the end:
    # text[:-3] on a secret returns all but the last three characters. Floor it
    # here rather than trusting every caller to guard, which is the promise the
    # return type already makes.
    return max(0, configured)


def get_log_mode() -> bool:
    """
    Whether file logging is enabled by config.
    :return: True when log mode is enabled
    """

    try:
        return get_config().getboolean(
            section="STONKSMITH", option="log_mode", fallback=False
        )

    except ValueError:
        # As with audit_mode: an unreadable value means "not enabled", not a
        # crash on the way to doing the work the user asked for.
        return False


def get_host_info_colors() -> list[str]:
    """
    The four colors used for host info output, falling back on anything
    malformed or the wrong length.
    :return: Exactly four color names
    """

    try:
        colors: list[str] = ast.literal_eval(
            node_or_string=get_config().get(
                section="STONKSMITH",
                option="host_info_colors",
                fallback=str(object=list(DEFAULT_HOST_INFO_COLORS)),
            )
        )

    except ValueError, SyntaxError:
        return list(DEFAULT_HOST_INFO_COLORS)

    # The isinstance check guards the len(), rather than a TypeError catching it
    # afterwards: "host_info_colors = 5" is a perfectly good literal, so
    # literal_eval returns it happily and len() is what raises -- a TypeError
    # out of a getter documented to fall back on anything malformed. Something
    # uncountable fails the four-name contract the same way a three-item list
    # does, so it takes the same exit.
    if not isinstance(colors, list | tuple) or len(colors) != 4:
        stonksmith_logger.error(msg="host_info_colors must have 4 values. Defaulting")
        return list(DEFAULT_HOST_INFO_COLORS)

    return list(colors)


def get_snaptrade_client_id() -> str:
    """
    The SnapTrade client id, prefixed PERS- on the free personal tier.

    Not a secret: it is half of a pair, and the consumer key it pairs with lives
    in the OS keyring. Together they are the whole of a personal-tier identity --
    there is no userId or userSecret, because SnapTrade resolves the user from
    the key itself.

    NOTE: ConfigParser lower-cases option names on both write and lookup, so
    "clientId" here resolves against a file containing either spelling.
    :return: The client id, or "" when unset
    """

    return get_config().get(section="SNAPTRADE", option="clientId", fallback="").strip()


def get_monarch_accounts() -> list[str]:
    """
    The Monarch accounts the monarch broker may sync, by Monarch's own name.

    An allow-list, not an exclusion list, and that is the point. Monarch
    aggregates *everything* -- the Schwab and Fidelity accounts SnapTrade
    already reads, the TSP the tsp broker values, checking accounts and credit
    cards -- so syncing all of it would count most of the portfolio twice.
    Nothing is synced until it is named here.

    One name per line, indented, spelled exactly as Monarch shows it.
    :return: Account names, with blank lines and surrounding space removed
    :rtype: list[str]
    """

    raw: str = get_config().get(section="MONARCH", option="accounts", fallback="")

    return [line.strip() for line in raw.splitlines() if line.strip()]


def get_monarch_shares_from_balance() -> list[str]:
    """
    Monarch accounts whose share count is worked out from the balance.

    Some aggregator connections, Ally Invest's among them, give Monarch a
    market value and no positions, so the positions are whatever was typed into
    Monarch by hand and drift with every purchase. The balance stays right. For
    an account that holds one fund and no cash, the balance over the fund's
    price is the share count, and naming the account here records that instead
    of the hand-typed count.

    One name per line, spelled as under ``[MONARCH] accounts``.
    :return: Account names, with blank lines and surrounding space removed
    :rtype: list[str]
    """

    raw: str = get_config().get(
        section="MONARCH", option="shares_from_balance", fallback=""
    )

    return [line.strip() for line in raw.splitlines() if line.strip()]


def get_monarch_savings_groups() -> list[str]:
    """
    Monarch category groups whose transactions are saving, not spending.

    Monarch counts a transfer as neither income nor spending, but a household
    that budgets its brokerage or savings deposits files them under an expense
    category group, and the cash-flow view then counts every dollar saved as a
    dollar spent. Naming the group here moves it out of spending and into
    saving in ``stonksmithdb cashflow`` and in
    ``[RETIREMENT] monthly_contribution = measured``.

    One name per line, spelled as Monarch shows the group; case and spacing
    are not compared.
    :return: Group names, with blank lines and surrounding space removed
    :rtype: list[str]
    """

    raw: str = get_config().get(section="MONARCH", option="savings_groups", fallback="")

    return [line.strip() for line in raw.splitlines() if line.strip()]


def get_wealthfolio_accounts() -> tuple[dict[str, str], list[str]]:
    """
    Which accounts ``wealthfolio --push`` saves into Wealthfolio, and as what.

    ``Source / Account = Wealthfolio name``, one per line: the label the export
    prints on the left, the account's name in Wealthfolio on the right. A
    mapping rather than a list because Wealthfolio caps a name at 50
    characters and most labels are longer, and an allow-list because a push
    replaces that date's snapshot: nothing is written into Wealthfolio until
    it is named here.

    Split on the last "=", as ``[ACCOUNTS] aliases`` is, since a label may
    hold one. A line with nothing on either side is refused and reported.
    :return: (label to Wealthfolio account name, the lines that were refused)
    :rtype: tuple[dict[str, str], list[str]]
    """

    raw: str = get_config().get(section="WEALTHFOLIO", option="accounts", fallback="")
    mapping: dict[str, str] = {}
    refused: list[str] = []

    for line in raw.splitlines():
        if not line.strip():
            continue

        label, sep, name = line.rpartition("=")

        if not sep or not label.strip() or not name.strip():
            refused.append(
                f"{line.strip()} (not 'Source / Account = Wealthfolio name')"
            )
            continue

        mapping[label.strip()] = name.strip()

    return mapping, refused


def get_wealthfolio_hand_priced() -> list[str]:
    """
    Fund codes the Wealthfolio export treats as unlisted funds, not tickers.

    A symbol with a space in it, TSP's ``L 2050``, is a fund StonkSmith prices
    by hand, and the push creates it in Wealthfolio as one. A plan's fund code
    with no space, a 529 portfolio's ``52901`` or a 401(k)'s ``P4Q2``, looks
    like a ticker and is not one: no exchange lists it, so Wealthfolio's
    importer can never confirm it. Named here, it is pushed like ``L 2050``.

    One symbol per line, as the source spells it; case is ignored.
    :return: Symbols, with blank lines and surrounding space removed
    :rtype: list[str]
    """

    raw: str = get_config().get(
        section="WEALTHFOLIO", option="hand_priced", fallback=""
    )

    return [line.strip() for line in raw.splitlines() if line.strip()]


def get_wealthfolio_cash() -> list[str]:
    """
    Symbols the Wealthfolio export counts as cash rather than as a holding.

    A broker's cash sweep, Fidelity's ``FCASH``, arrives as a position with a
    symbol, but it is the account's cash and no exchange lists it. Named here,
    its value goes into the account's ``$CASH`` row.

    One symbol per line, as the source spells it; case is ignored.
    :return: Symbols, with blank lines and surrounding space removed
    :rtype: list[str]
    """

    raw: str = get_config().get(section="WEALTHFOLIO", option="cash", fallback="")

    return [line.strip() for line in raw.splitlines() if line.strip()]


#: The only hosts ``[WEALTHFOLIO] url`` may name over plain http: traffic to
#: them never leaves the machine. Literal addresses, not ``localhost``, which
#: is a name and resolves however the resolver is told to.
WEALTHFOLIO_LOOPBACK: frozenset[str] = frozenset({"127.0.0.1", "::1"})


@dataclass(frozen=True, slots=True)
class WealthfolioServer:
    """A Wealthfolio server ``wealthfolio --push`` reaches by URL."""

    #: The MCP endpoint, ending in ``/mcp``.
    endpoint: str

    #: The CA certificate to verify it against, or None for the public roots.
    ca_file: Path | None


def get_wealthfolio_server() -> tuple[WealthfolioServer | None, list[str]]:
    """
    The Wealthfolio server ``wealthfolio --push`` saves into, when it is one.

    ``[WEALTHFOLIO] url`` names a self-hosted Wealthfolio, such as
    ``https://wealthfolio.example.lan``. Left empty, the push looks for the
    desktop app on this machine instead, as it always has.

    The request carries a bearer token, so the URL must be https. Plain http is
    accepted only to 127.0.0.1 or [::1], where it never leaves the machine. A
    URL with a user, a query or a fragment is refused rather than trimmed.
    ``/mcp`` is added when the URL does not already end in it.

    ``[WEALTHFOLIO] ca_file`` is for a server whose certificate comes from a
    private CA, such as a home lab's. When it is set, that file is the only CA
    the server is verified against.
    :return: (the server, or None for the desktop app; what was refused)
    :rtype: tuple[WealthfolioServer | None, list[str]]
    """

    config: configparser.ConfigParser = get_config()
    raw: str = config.get(section="WEALTHFOLIO", option="url", fallback="").strip()
    ca: str = config.get(section="WEALTHFOLIO", option="ca_file", fallback="").strip()

    if not raw:
        if ca:
            return None, ["ca_file is set but url is not, so it is not used"]

        return None, []

    try:
        parts: urllib.parse.SplitResult = urllib.parse.urlsplit(raw)
        host: str = parts.hostname or ""
        _ = parts.port

    except ValueError:
        return None, [f"url {raw!r} is not a URL"]

    if parts.scheme not in ("https", "http") or not host:
        return None, [f"url {raw!r} is not an https URL"]

    if parts.scheme == "http" and host not in WEALTHFOLIO_LOOPBACK:
        return None, [
            (
                f"url {raw!r} would send the token in clear; use https, or "
                "http only to 127.0.0.1"
            )
        ]

    if parts.username is not None or parts.password is not None:
        return None, ["url must not carry a user or password"]

    if parts.query or parts.fragment:
        return None, [f"url {raw!r} must not carry a query or a fragment"]

    path: str = parts.path.rstrip("/")

    if not path.endswith("/mcp"):
        path += "/mcp"

    ca_file: Path | None = None

    if ca:
        ca_file = Path(ca).expanduser()

        if not ca_file.is_file():
            return None, [f"ca_file {ca!r} is not a file"]

    endpoint: str = urllib.parse.urlunsplit((parts.scheme, parts.netloc, path, "", ""))

    return WealthfolioServer(endpoint=endpoint, ca_file=ca_file), []


def get_snaptrade_excluded_accounts() -> list[str]:
    """
    Accounts the SnapTrade sync must leave to another broker.

    An account reachable both through SnapTrade and through a dedicated broker
    -- a Schwab-held 529 that schwab529plan already scrapes -- is otherwise
    written twice, into two databases and two worksheet tabs. Nothing in
    StonkSmith adds those tabs together, so it corrupts nothing on its own; a
    dashboard that sums them counts the money twice and says nothing.

    Config rather than a flag alone: which broker owns which account is a
    standing fact about the setup, and a run from cron has nobody to remember
    it. ``--exclude`` adds to this rather than replacing it.

    One label per line, in the "Brokerage / Account" form the sync already
    prints in its skip messages, so what to paste here is whatever the run
    called the account.
    :return: Labels to skip, with blank lines and surrounding space removed
    :rtype: list[str]
    """

    raw: str = get_config().get(
        section="SNAPTRADE", option="exclude_accounts", fallback=""
    )

    return [line.strip() for line in raw.splitlines() if line.strip()]


def process_secret(text: str | None) -> str:
    """
    Mask a secret for display.

    Secrets are fully masked unless audit mode is enabled, in which case the
    first ``reveal_chars_of_pwd`` characters are shown so an operator can tell
    two credentials apart without exposing either one.
    :param text: The secret to mask, or None
    :return: A display-safe string that never contains the full secret
    """

    mask: str = "*" * 8

    if not text:
        return ""

    reveal: int = get_reveal_chars()

    if not get_audit_mode() or reveal <= 0:
        return mask

    return f"{text[:reveal]}{mask}"


def get_tsp_fund() -> str:
    """
    Which TSP fund the account holds.

    One fund, not an allocation: TSP reports units per fund and a member in a
    single Lifecycle fund -- the common case -- has exactly one unit count.
    Multi-fund support belongs in the statement importer, which already reads a
    row per fund, rather than in a config string nobody can keep in sync.
    :return: The fund name as the price file spells it, or "" when unset
    :rtype: str
    """

    return get_config().get(section="TSP", option="fund", fallback="").strip()


def get_tsp_units() -> tuple[float | None, str]:
    """
    The unit count to value, and the date it was true.

    Both, always. A TSP mark is units times a share price and the two are true
    as of different days -- the price is today's, the units are as old as the
    last statement. Returning the count alone would leave every caller free to
    present a three-month-old number as current, which is the failure this
    broker exists to avoid.
    :return: (units, as-of date as written); units is None when unset
    :rtype: tuple[float | None, str]
    """

    config = get_config()
    raw: str = config.get(section="TSP", option="units", fallback="").strip()
    as_of: str = config.get(section="TSP", option="units_as_of", fallback="").strip()

    try:
        return (finite(raw) if raw else None), as_of

    except ValueError:
        # A typo must not read as zero units, which would value the account at
        # nothing and look like a real answer.
        return None, as_of


def get_tsp_price_url() -> str:
    """
    Where the published share price history lives.

    Overridable in config because this is the one part of the broker that TSP
    can move without warning, and a URL in a config file is fixable without a
    release. But it ships with a working value, because the broker exists to run
    unattended and a URL nobody has filled in makes that impossible.

    Blank counts as unset, not as "download nothing". Installs predating the
    default already carry a literal ``price_url =`` line -- ``get_config()``
    backfills only options that are *absent* -- so keying off emptiness rather
    than presence is what lets them pick the default up.
    :return: The configured URL, or the published default when unset
    :rtype: str
    """

    configured: str = (
        get_config().get(section="TSP", option="price_url", fallback="").strip()
    )

    return configured or DEFAULT_TSP_PRICE_URL


def get_tsp_rank() -> str:
    """
    The member's pay grade, which picks a row out of the DFAS pay tables.

    Returned as written rather than validated here. helpers.dfas.normalize_grade
    owns what a grade may look like, and it is the broker that has to report an
    unusable one -- a getter that quietly returned "" for "Sergeant" would leave
    the run saying no rank was configured when one plainly was.
    :return: The grade as configured, or "" when unset
    :rtype: str
    """

    return get_config().get(section="TSP", option="rank", fallback="").strip()


def get_tsp_basd() -> str:
    """
    Basic Active Service Date, from which time in service is counted.

    A string, not a date, for the same reason units_as_of is one: a caller that
    parses it can say "Unreadable basd 'Jan 5 2019'; expected YYYY-MM-DD", where
    a getter returning None cannot tell a typo from an empty line.
    :return: The date as written, or "" when unset
    :rtype: str
    """

    return get_config().get(section="TSP", option="basd", fallback="").strip()


def get_tsp_contributions() -> tuple[float | None, float | None]:
    """
    What share of basic pay the member and their agency contribute.

    Percentages, because that is what a member elects and what an agency match
    is expressed as -- and because it needs no LES to know. Both, always: they
    buy units together each month and reporting one without the other would
    understate the account by exactly the other one.

    A malformed figure is None rather than 0.0, the same rule get_tsp_units()
    follows. A typo must not read as "contributed nothing", which values the
    accrual at zero and looks like a real answer.
    :return: (member percent, agency percent); either is None when unset or
        unreadable
    :rtype: tuple[float | None, float | None]
    """

    config = get_config()

    def percent(option: str) -> float | None:
        raw: str = config.get(section="TSP", option=option, fallback="").strip()

        try:
            return finite(raw.rstrip("%")) if raw else None

        except ValueError:
            return None

    return percent(option="member_contribution"), percent(option="agency_contribution")


def get_tsp_contribution_day() -> int | None:
    """
    Which day of the month a contribution posts.

    Configurable because when the money lands is a fact about the member's pay
    cycle rather than about TSP, and because the price it buys at is the price
    on that day. Blank means the last day of the month, which is what the
    accrual uses when this is unset.

    A day past the end of a short month is clamped by the caller rather than
    refused here, so "31" is a usable answer in February.
    :return: A day of the month, or None when unset or unreadable
    :rtype: int | None
    """

    raw: str = (
        get_config().get(section="TSP", option="contribution_day", fallback="").strip()
    )

    try:
        day = int(raw) if raw else None

    except ValueError:
        return None

    return day if day is None or 1 <= day <= 31 else None


def get_tsp_pay_table_url() -> str:
    """
    Where the published basic pay tables live.

    Overridable for the same reason price_url is: this is a URL on somebody
    else's site, and a config line is fixable without waiting for a release.
    Blank counts as unset rather than as "download nothing", so an install that
    backfilled an empty line still picks the default up.
    :return: The configured base URL, or the published default when unset
    :rtype: str
    """

    configured: str = (
        get_config().get(section="TSP", option="pay_table_url", fallback="").strip()
    )

    return configured or DEFAULT_DFAS_PAY_URL


def get_asset_classes() -> dict[str, str]:
    """
    Which symbol belongs to which asset class, as the operator declared it.

    No source StonkSmith reads supplies an asset class: SnapTrade gives a ticker,
    a scraped 529 gives a fund code, TSP gives a fund. They are the same field --
    HoldingRow.symbol is "the ticker, or the fund code for sources that do not
    trade in tickers" -- which is what makes one hand-kept table enough to cover
    all five brokers. Deriving the class instead would take an external lookup or
    a guess, and a guess buried in a dashboard formula is worse than a dimension
    the tab does not claim to have.

    Config rather than a flag, for the reason exclude_accounts is: which fund is
    which asset class is a standing fact about the portfolio, and a run from cron
    has nobody to remember it.

    One "SYMBOL = Class" per line. Split on the first "=" so a class name may
    contain one; a line without a separator is dropped rather than guessed at.
    Keys keep the case they were typed in, because they are matched against the
    symbol exactly as the source spelled it -- which is also why this is parsed
    out of one option's value rather than read as a section of options, since
    ConfigParser lower-cases option names and "VTI" would arrive as "vti".
    :return: Symbol to class name, later duplicates winning
    :rtype: dict[str, str]
    """

    raw: str = get_config().get(
        section="ALLOCATION", option="asset_classes", fallback=""
    )

    classes: dict[str, str] = {}

    for line in raw.splitlines():
        symbol, sep, name = line.partition("=")

        if not sep or not symbol.strip() or not name.strip():
            continue

        classes[symbol.strip()] = name.strip()

    return classes


@dataclass(frozen=True, slots=True)
class ManualHolding:
    """
    One symbol in an account valued from a unit count the operator supplies.

    An account is every holding sharing its name; see
    :func:`manual_holdings_by_account`.

    Units and a symbol rather than a balance, on the rule the [TSP] comment
    states: a balance is true for one day and would silently rot, while a unit
    count only moves when money does. ``units_as_of`` rides along because an
    account priced from an old count is right if nothing has been paid in and
    wrong by exactly what has -- and the date is the only way to tell.
    """

    name: str
    symbol: str
    units: float
    units_as_of: str

    #: What was paid, where the operator knows it. Optional because most
    #: portals that cannot be scraped cannot be asked this either -- and None
    #: rather than zero, so the brief renders a dash instead of reporting a
    #: position that has made exactly its whole value.
    cost_basis: float | None = None


def manual_holdings_by_account(
    held: Iterable[ManualHolding],
) -> dict[str, list[ManualHolding]]:
    """
    The configured holdings grouped into the accounts they are in.

    The order is the config file's, and the first line of an account means
    something: it is the symbol the account's recurring deposit buys.
    :param held: The configured holdings
    :return: Account name to its holdings, both in configured order
    :rtype: dict[str, list[ManualHolding]]
    """

    accounts: dict[str, list[ManualHolding]] = {}

    for one in held:
        accounts.setdefault(one.name, []).append(one)

    return accounts


def manual_account_key(
    holdings: Sequence[ManualHolding], stored: Container[str] = ()
) -> str:
    """
    The database key one manual account is recorded under.

    The key was "SYMBOL - Name" when an account held one symbol, and it is what
    the account's history hangs from, so it stays that. Which symbol is the
    first one already stored under, not simply the first one listed: a line
    added above an old one would otherwise start a second account and leave the
    first in every total at its last value.
    :param holdings: The account's holdings, in configured order
    :param stored: Keys the database already has
    :return: The account key
    :rtype: str
    """

    keys: list[str] = [f"{held.symbol} - {held.name}" for held in holdings]

    return next((key for key in keys if key in stored), keys[0])


def get_manual_accounts() -> tuple[list[ManualHolding], list[str]]:
    """
    Accounts that can be seen but not scraped, and the lines that made no sense.

    Two returns, because a line that does not parse must not be dropped in
    silence. This is hand-typed configuration for an account no source will ever
    correct: a mistyped unit count produces a plausible number and a mistyped
    line produces nothing at all, and the second one is only distinguishable
    from "no manual accounts configured" if somebody says so.

    Four fields split on "|" rather than on whitespace, because an account name
    has spaces in it and a fund symbol does not have a pipe. A fifth is
    optional and carries what was paid, so an account that knows its cost basis
    reports a gain rather than the dash every unpriced holding shows.

    Lines sharing a name are one account holding several symbols. The same
    symbol twice under one name is refused rather than added up: it is an
    updated count pasted beside the old one far more often than a second lot,
    and adding those would nearly double the account.
    :return: (the holdings, the lines that could not be read)
    :rtype: tuple[list[ManualHolding], list[str]]
    """

    raw: str = get_config().get(section="MANUAL", option="accounts", fallback="")
    accounts: list[ManualHolding] = []
    seen: set[tuple[str, str]] = set()
    refused: list[str] = []

    for line in raw.splitlines():
        if not line.strip():
            continue

        fields: list[str] = [field.strip() for field in line.split("|")]

        # Four required, a fifth optional. The required ones must all be filled
        # in: a blank symbol or a blank date is a half-written line, and half a
        # line is the shape a copy-paste leaves behind.
        if len(fields) not in (4, 5) or not all(fields[:4]):
            refused.append(line.strip())
            continue

        name, symbol, units, as_of = fields[:4]
        paid: str = fields[4] if len(fields) == 5 else ""

        try:
            held = finite(units)
            cost: float | None = finite(paid) if paid else None

        except ValueError:
            refused.append(line.strip())
            continue

        # A negative unit count is not a short position here -- nothing in this
        # format can express one -- it is a typo that would subtract from the
        # portfolio while looking like a holding. A negative cost is the same
        # kind of mistake and would report a gain larger than the position.
        if (
            held < 0
            or (cost is not None and cost < 0)
            or (name, symbol.upper()) in seen
        ):
            refused.append(line.strip())
            continue

        seen.add((name, symbol.upper()))
        accounts.append(
            ManualHolding(
                name=name,
                symbol=symbol,
                units=held,
                units_as_of=as_of,
                cost_basis=cost,
            )
        )

    return accounts, refused


@dataclass(frozen=True, slots=True)
class ManualContribution:
    """
    A recurring deposit into one manual account, as the operator states it.

    The manual broker's one known inaccuracy is the one TSP's had: a unit count
    is true on the day it was typed and short by every deposit since. An account
    on a recurring schedule -- a Trump Account funded monthly from the app is the
    case this was written for -- states its own schedule, so the deposits since
    the count can be priced at the close on the day each one posted.

    Dollars, not units, because dollars are what the schedule is written in:
    units depend on the price the deposit bought at, which is the part the run
    looks up.
    """

    name: str
    amount: float

    #: Day of the month the deposit posts. None means the last day of each
    #: month, the same default TSP's contribution_day uses.
    day: int | None = None


def get_manual_contributions() -> tuple[dict[str, ManualContribution], list[str]]:
    """
    Recurring deposits keyed by the manual account they go into, and the lines
    that made no sense.

    Keyed by the account's name exactly as [MANUAL] accounts spells it, so the
    broker can say when a line names an account that does not exist -- a
    renamed account would otherwise lose its estimate in silence, and the mark
    would drift low with nothing to say why.

    A second line for the same account is refused rather than summed or
    overwritten: two schedules for one account is either a copy-paste or two
    deposits that belong on one line, and guessing which would put a plausible
    wrong number into every mark.
    :return: (the contributions by account name, the lines that could not be read)
    :rtype: tuple[dict[str, ManualContribution], list[str]]
    """

    raw: str = get_config().get(section="MANUAL", option="contributions", fallback="")
    found: dict[str, ManualContribution] = {}
    refused: list[str] = []

    for line in raw.splitlines():
        if not line.strip():
            continue

        fields: list[str] = [field.strip() for field in line.split("|")]

        if len(fields) not in (2, 3) or not all(fields[:2]):
            refused.append(line.strip())
            continue

        name, amount = fields[:2]
        posts: str = fields[2] if len(fields) == 3 else ""

        try:
            dollars = finite(amount)
            day: int | None = int(posts) if posts else None

        except ValueError:
            refused.append(line.strip())
            continue

        # Zero or less is not a schedule, it is a typo -- and a negative one
        # would subtract units from the account while looking like a deposit.
        if dollars <= 0 or (day is not None and not 1 <= day <= 31) or name in found:
            refused.append(line.strip())
            continue

        found[name] = ManualContribution(name=name, amount=dollars, day=day)

    return found, refused


def get_account_aliases() -> dict[str, str]:
    """
    What the operator calls each account, where that differs from the broker.

    Keyed on the "Source / Account" label rather than on the account key, which
    is the one debatable choice here. The key is the stable identity and the
    display name is explicitly not -- so keying on the name means a broker
    renaming an account drops its alias.

    The label wins anyway, for two reasons. It is the spelling
    ``exclude_accounts`` already uses, so a label copied out of a run works in
    either option and an operator does not have to learn that two adjacent
    settings identify the same account differently. And an account key is an
    opaque SnapTrade identifier that appears nowhere a person reads; asking
    somebody to find one in order to rename an account is asking them not to
    bother. The dropped-alias case is handled by reporting a line that matched
    nothing, which is a better outcome than a silent revert either way.

    Split on the last "=" rather than the first, unlike the asset class table:
    an account name may contain one and a class name is far less likely to. A
    line without a separator is dropped rather than guessed at.
    :return: Label to display name, later duplicates winning
    :rtype: dict[str, str]
    """

    raw: str = get_config().get(section="ACCOUNTS", option="aliases", fallback="")
    aliases: dict[str, str] = {}

    for line in raw.splitlines():
        label, sep, name = line.rpartition("=")

        if not sep or not label.strip() or not name.strip():
            continue

        aliases[label.strip()] = name.strip()

    return aliases


def get_expense_ratios() -> tuple[dict[str, float], list[str]]:
    """
    What each fund charges to hold it, as a percentage of the money in it.

    Stated rather than fetched, and that is a decision about reliability rather
    than about effort. The figure lives in Yahoo's ``quoteSummary``, which is
    gated behind a cookie-and-crumb handshake that answered "Too Many Requests"
    on every attempt from this machine -- a materially different class of
    dependency from the chart endpoint the prices and dividends come from, which
    needs no credential and has never refused. A morning brief that breaks when
    somebody else's rate limiter is unhappy is not one worth scheduling.

    An expense ratio also barely moves: funds restate them about once a year, in
    a prospectus. A number that changes annually is a poor reason to make a
    network call every night.

    Percentages, so "0.02" for two basis points rather than "0.0002". That is
    how every fund page prints it, and asking somebody to convert on the way in
    is asking for a factor-of-a-hundred error in a figure nobody re-checks.

    The bound below is a sanity cap on gross errors and not a guard against that
    factor: a ratio ten or a hundred times too large is still a plausible
    percentage, so it is accepted and the resulting fee looks entirely credible.
    Copy the figure; do not convert it.
    :return: (symbol to percentage, the lines that were refused)
    :rtype: tuple[dict[str, float], list[str]]
    """

    raw: str = get_config().get(section="FEES", option="expense_ratios", fallback="")
    ratios: dict[str, float] = {}
    refused: list[str] = []

    for line in raw.splitlines():
        symbol, sep, ratio = line.rpartition("=")

        if not sep or not symbol.strip() or not ratio.strip():
            continue

        try:
            value = finite(ratio.strip().rstrip("%").replace(",", ""))

        except ValueError:
            refused.append(f"{line.strip()} (not a percentage)")
            continue

        # A sanity cap, and worth being exact about what it does and does not
        # do. Ten percent is above any fund anybody holds, so it catches a gross
        # error -- 20 or 200 from a decimal in the wrong place entirely.
        #
        # It does not catch the mistake that matters. "0.2" meant as "0.02" is
        # ten times the truth and "2" is a hundred times, and both are inside
        # any bound wide enough to admit a real fund, because a two percent
        # expense ratio genuinely exists. No validation can separate them: the
        # figure has to be right going in, and what the brief can do about a
        # wrong one is nothing.
        if not 0.0 <= value <= 10.0:
            refused.append(f"{line.strip()} (expected a percentage like 0.02)")
            continue

        ratios[symbol.strip()] = value

    return ratios, refused


def get_allocation_targets() -> tuple[dict[str, float], list[str]]:
    """
    The share of the portfolio each asset class is meant to hold.

    Stated rather than derived, for the reason ``get_asset_classes`` is: no
    source knows what anybody is aiming at. What this enables is a factual
    comparison -- held against intended -- and deliberately not a
    recommendation. The brief reports the distance; what to do about it is a
    decision this tool has no business making.

    Percentages, so "85" rather than "0.85". A set that does not sum to about a
    hundred is reported rather than normalised: scaling 40/40 up to 50/50 would
    silently invent an intention, and the likeliest cause is a class the
    operator meant to add and has not.
    :return: (class to percentage, the lines that were refused)
    :rtype: tuple[dict[str, float], list[str]]
    """

    raw: str = get_config().get(section="ALLOCATION", option="targets", fallback="")
    targets: dict[str, float] = {}
    refused: list[str] = []

    for line in raw.splitlines():
        label, sep, share = line.rpartition("=")

        if not sep or not label.strip() or not share.strip():
            continue

        try:
            value = finite(share.strip().rstrip("%").replace(",", ""))

        except ValueError:
            refused.append(f"{line.strip()} (not a percentage)")
            continue

        if not 0.0 <= value <= 100.0:
            refused.append(f"{line.strip()} (a share must be between 0 and 100)")
            continue

        targets[label.strip()] = value

    return targets, refused


def get_drift_band() -> float:
    """
    How far a class may sit from its target before the brief says so.

    In percentage points. Five by default, which is the width most rebalancing
    rules of thumb use -- and it is a threshold for *mentioning* a gap, never a
    trigger for acting on one.
    :return: The band, in points
    :rtype: float
    """

    raw: str = get_config().get(section="ALLOCATION", option="drift_band", fallback="")

    try:
        band: float = finite(raw) if raw.strip() else 5.0

    except ValueError:
        return 5.0

    return band if band >= 0 else 5.0


def get_index_tracking() -> dict[str, str]:
    """
    Which index each fund follows, so two tickers for one market are seen as one.

    The audit's overlap check rests on this. FXAIX, SWPPX, VOO and the TSP C
    Fund are four symbols and one S&P 500; every source reports them as
    unrelated, and the asset-class table cannot tell them apart either, since
    all four are "US Stock". Stated rather than looked up, for the reason the
    asset classes are: no source this tool reads names a fund's benchmark, and
    a guess from the fund's name would group a growth fund with its index.

    How fine to cut it is the operator's call, and the label is only a group
    name. "S&P 500" on FXAIX and VOO says those two are the same holding;
    "US Stock Market" on VTI and SPYM as well says the operator counts the
    large-cap overlap between them as the same money.

    One "SYMBOL = Index" per line, split on the first "=", with keys kept in
    the case they were typed -- the same shape and the same reasons as
    ``[ALLOCATION] asset_classes``. A line without a separator is dropped.
    :return: Symbol to index label, later duplicates winning
    :rtype: dict[str, str]
    """

    raw: str = get_config().get(section="ALLOCATION", option="tracks", fallback="")
    tracked: dict[str, str] = {}

    for line in raw.splitlines():
        symbol, sep, index = line.partition("=")

        if not sep or not symbol.strip() or not index.strip():
            continue

        tracked[symbol.strip()] = index.strip()

    return tracked


def get_fee_flag() -> float:
    """
    The expense ratio above which the audit names a fund.

    A percentage, read the way ``[FEES] expense_ratios`` is written: 0.25 for
    twenty-five basis points. A quarter of a percent by default, which is
    roughly ten times what a broad index fund charges now -- high enough that
    every index fund passes, low enough that an actively managed fund or an
    old share class does not. A threshold for *mentioning* a fund, never a
    verdict on it: a 401k may offer nothing cheaper.

    Anything unreadable, negative or not finite answers the default rather
    than raising, on ``get_drift_band``'s reasoning: a typo here should cost a
    setting, not the report.
    :return: The threshold, as a percentage
    :rtype: float
    """

    raw: str = get_config().get(section="FEES", option="flag_above", fallback="")

    try:
        flag: float = finite(raw) if raw.strip() else DEFAULT_FEE_FLAG

    except ValueError:
        return DEFAULT_FEE_FLAG

    return flag if flag >= 0 else DEFAULT_FEE_FLAG


def get_review_benchmark() -> tuple[str, str]:
    """
    The fund ``stonksmithdb review`` compares the year against.

    Blank switches the comparison off, and with it the one request that command
    makes. Anything that is not shaped like a ticker is refused rather than put
    in a URL.
    :return: (the ticker in upper case, or ""; why it was refused, or "")
    :rtype: tuple[str, str]
    """

    raw: str = (
        get_config().get(section="REVIEW", option="benchmark", fallback="").strip()
    )

    if raw and not re.fullmatch(r"[A-Za-z][A-Za-z0-9.-]{0,9}", raw):
        return "", f"[REVIEW] benchmark is not a ticker: {raw!r}"

    return raw.upper(), ""


def get_taxable_accounts() -> list[str]:
    """
    The accounts whose gains and losses are taxed as they are realised.

    Stated rather than inferred. No source this tool reads says reliably
    whether an account is a brokerage or an IRA -- SnapTrade's category is
    blank for some brokerages, and a scraped portal never says -- and the two
    wrong guesses are not equally cheap. Calling an IRA taxable would offer a
    loss to harvest that does not exist; calling a brokerage tax-advantaged
    only hides one. So nothing is taxable until the operator says so, and the
    harvest report says that it found nothing to check rather than nothing to
    harvest.

    One "Source / Account" label per line, the spelling ``exclude_accounts``
    and ``[ACCOUNTS] aliases`` already use, so a label copied out of either
    works here. The match is made in ``etc.harvest``, which also accepts the
    account under its alias and reports a line that matched nothing.
    :return: Labels, with blank lines and surrounding space removed
    :rtype: list[str]
    """

    raw: str = get_config().get(section="TAX", option="taxable_accounts", fallback="")

    return [line.strip() for line in raw.splitlines() if line.strip()]


def get_harvest_floor() -> float:
    """
    The smallest loss, in dollars, that the harvest report names.

    A position down three dollars is a loss, and selling it is not worth a line
    or a trade. A hundred by default. Anything unreadable, negative or not
    finite answers the default rather than raising, on ``get_fee_flag``'s
    reasoning: a typo here should cost a setting, not the report.
    :return: The floor, in dollars
    :rtype: float
    """

    raw: str = get_config().get(section="TAX", option="min_loss", fallback="")

    try:
        floor: float = finite(raw) if raw.strip() else DEFAULT_HARVEST_FLOOR

    except ValueError:
        return DEFAULT_HARVEST_FLOOR

    return floor if floor >= 0 else DEFAULT_HARVEST_FLOOR


def get_account_costs() -> tuple[dict[str, float], list[str]]:
    """
    What the operator paid, for accounts whose source will not say.

    Three real holdings report no cost basis and each refuses for its own
    reason, which is why this is stated rather than derived. A Fidelity 401k
    reaches SnapTrade as ``kind: "other"`` carrying units and price and nothing
    else -- not even eligible for tax lots. A Schwab 529 arrives as a bare
    balance with no symbol at all. And the TSP unit count is anchored to a
    figure typed off a quarterly statement, so the only units whose cost is
    known are the ones accrued since; reporting *those* as the basis would put
    a five-figure balance against a few hundred dollars and print a gain of
    some two thousand percent. A partial cost basis is worse than none.

    Keyed on the "Source / Account" label, and read against the label the
    *broker* gave -- the same spelling ``exclude_accounts`` matches and
    ``[ACCOUNTS] aliases`` renames from. Under `[ACCOUNTS]` beside them rather
    than in a section of its own for that reason: three settings identify an
    account, and one rule for saying which is what stops a line that works in
    one from doing nothing in another.

    Refusals are returned rather than raised. A cost that will not parse is a
    typo in a config file, and the honest outcome is a holding that still shows
    a dash plus a line saying why -- not a failed morning, and emphatically not
    a zero, which would report the position's whole value as gain.
    :return: (label to cost, the lines that were refused)
    :rtype: tuple[dict[str, float], list[str]]
    """

    raw: str = get_config().get(section="ACCOUNTS", option="cost_basis", fallback="")
    costs: dict[str, float] = {}
    refused: list[str] = []

    for line in raw.splitlines():
        label, sep, amount = line.rpartition("=")

        if not sep or not label.strip() or not amount.strip():
            continue

        # Punctuation stripped before parsing, since a figure copied off a
        # statement arrives as "$1,300.00" and refusing that would be pedantry
        # about a value nobody could misread.
        # finite() rather than float(), because the sign test below cannot see
        # NaN: `nan < 0` is False, so it would land in the cost basis and turn
        # the gain, the growth and the win/loss flag into nan with it.
        try:
            cost = finite(amount.strip().lstrip("$").replace(",", "").replace("_", ""))

        except ValueError:
            refused.append(f"{line.strip()} (not an amount)")
            continue

        # Negative is refused rather than clamped. A cost basis below zero is
        # not a number anybody meant, and passing it through would report a
        # growth percentage with the sign inverted.
        if cost < 0:
            refused.append(f"{line.strip()} (a cost cannot be negative)")
            continue

        costs[label.strip()] = cost

    return costs, refused


#: The colours an account may be tagged with.
#:
#: A closed set, and that is a safety property rather than a style guide: the
#: value is written into an HTML class attribute, and a config file is not a
#: stylesheet. Anything outside this is reported and dropped, so a typo produces
#: an uncoloured row and a line of output rather than markup nobody wrote.
ACCOUNT_COLORS: frozenset[str] = frozenset(
    {"green", "pink", "blue", "yellow", "orange", "purple", "grey"}
)


def get_account_colors() -> tuple[list[tuple[str, str]], list[str]]:
    """
    Whose account is whose, for the brief to colour by.

    A list of pairs rather than a dict, because the order is part of the rule:
    the match is a substring of the display name and the first line that matches
    wins, so "Joint = yellow" written above "Alex = green" would colour a
    joint account Alex holds. A dict would keep the order in practice and say
    nothing about depending on it.

    Substring rather than exact, so one line covers every account a person
    holds -- "Alex" catches the IRA, the brokerage and the 401(k) without
    naming each. Matched against the display name *after* aliases are applied,
    which is the name a reader sees and therefore the one they would write here.
    :return: (the (match, colour) pairs in order, the lines that were refused)
    :rtype: tuple[list[tuple[str, str]], list[str]]
    """

    raw: str = get_config().get(section="ACCOUNTS", option="colors", fallback="")
    pairs: list[tuple[str, str]] = []
    refused: list[str] = []

    for line in raw.splitlines():
        match, sep, color = line.rpartition("=")

        if not sep or not match.strip() or not color.strip():
            if line.strip():
                refused.append(line.strip())
            continue

        chosen: str = color.strip().casefold()

        if chosen not in ACCOUNT_COLORS:
            # Named rather than silently dropped: an unrecognised colour leaves
            # a row uncoloured, which looks exactly like an account nobody wrote
            # a line for.
            refused.append(line.strip())
            continue

        pairs.append((match.strip(), chosen))

    return pairs, refused


def get_brief_open_browser() -> bool:
    """
    Whether the morning brief opens itself once it is written.

    True by default, which is the opposite of how the rest of this tool behaves
    and is the whole point of the feature: a brief nobody opens is a file, and
    the thing being automated here is the remembering. `brief --no-open` overrides
    it for a scripted run, so the default is about the LaunchAgent rather than
    about every invocation.
    :return: True when the rendered file should be opened
    :rtype: bool
    """

    try:
        return get_config().getboolean(
            section="BRIEF", option="open_browser", fallback=True
        )

    except ValueError:
        # As with audit_mode and log_mode: an unreadable value is not a reason to
        # take down the command on its way to doing the work asked of it. The
        # brief is still rendered and its path still printed.
        return True


def get_brief_keep_days() -> int:
    """
    How many days of rendered briefs to keep.

    Zero means keep everything, and is a real answer rather than a disabled
    feature: the rendered files are the only record of what a given morning
    actually showed, and once the baseline has moved past a date the databases
    cannot reconstruct it.

    A negative is treated as zero. It would otherwise put the cutoff in the
    future and delete every brief including the one just written, which is not a
    tidier policy but a broken one -- the same reasoning `stale` applies to a
    negative day count.
    :return: A non-negative day count
    :rtype: int
    """

    try:
        configured: int = get_config().getint(
            section="BRIEF", option="keep_days", fallback=90
        )

    except ValueError:
        return 90

    return max(0, configured)


#: Where a symbol's quote page lives. Yahoo rather than each fund company's own
#: site, and deliberately: the project already reads prices from
#: query1.finance.yahoo.com for the manual broker, so
#: this is the human-facing page of a source already trusted for the numbers.
#: Linking Schwab funds to schwab.com and Fidelity funds to fidelity.com would
#: mean a table of per-brokerage URL shapes, each restyled on somebody else's
#: schedule, to reach pages carrying the same figures.
DEFAULT_FUND_LINK = "https://finance.yahoo.com/quote/{symbol}"


def get_brief_fund_link() -> str:
    """
    The URL template a holding's symbol links to.

    **Refused unless it is https**, because the value is written into an href and
    a config file is not a place to put "javascript:". A template that is not a
    URL is reported by the caller and the links are simply absent, which is the
    same outcome as not configuring one.

    Blank counts as unset rather than as "no links", so an install that
    backfilled an empty line picks the default up -- the rule the TSP price_url
    already follows.
    :return: A template containing {symbol}, or "" when it was refused
    :rtype: str
    """

    configured: str = (
        get_config().get(section="BRIEF", option="fund_link", fallback="").strip()
    )
    template: str = configured or DEFAULT_FUND_LINK

    if not template.lower().startswith("https://") or "{symbol}" not in template:
        return ""

    return template


def get_brief_min_position() -> float:
    """
    The smallest position worth a row in the holdings table.

    A settlement account leaves eight cents of a sweep fund sitting beside a
    real holding, and it renders as a full row with a dash in every derived
    column. It is not wrong -- the money is there -- it is just not a holding
    anybody is tracking, and a table where one row in twelve is noise is a table
    that gets skimmed.

    Display only. Whatever falls below this is still counted in every total, so
    the portfolio value, the invested figure and the cash line are unchanged by
    it -- and the count of what was hidden is stated under the table, on the same
    rule the movers cap follows. A row removed from a page is a presentation
    choice; a dollar removed from a total is a lie.

    Zero shows everything, which is a real answer rather than a disabled feature.
    :return: A non-negative floor in the account's currency
    :rtype: float
    """

    raw: str = get_config().get(section="BRIEF", option="min_position", fallback="")

    try:
        configured: float = finite(raw) if raw.strip() else 1.0

    except ValueError:
        return 1.0

    return max(0.0, configured)


def get_brief_movers() -> int:
    """
    How many accounts and positions the brief has room for.

    Floored at one rather than at zero. A brief rendering no movers at all is
    indistinguishable from one where nothing moved, and this feature exists
    precisely to keep those two apart.
    :return: A positive row count
    :rtype: int
    """

    try:
        configured: int = get_config().getint(
            section="BRIEF", option="movers", fallback=8
        )

    except ValueError:
        return 8

    return max(1, configured)


def get_spreadsheet_id() -> str:
    """
    Which spreadsheet to write, by id rather than by name.

    The id is what removes the Drive scope. ``gspread``'s ``Client.open(title)``
    is a Drive ``files.list`` search, and it is the *only* call in StonkSmith
    that touches Drive at all -- every read and write past it is Sheets API. So
    asking for a title is what made the stored refresh token reach the whole of
    the operator's Drive; asking for an id lets the grant narrow to spreadsheets
    alone. See SECURITY.md.

    Blank is unset, and the caller refuses rather than falling back to a name
    search. That is deliberate: a fallback would re-request the Drive scope and
    quietly restore the reach this removed, and an option that silently does the
    insecure thing when it is blank is worse than one that says it is missing.
    :return: The configured spreadsheet id, or "" when unset
    :rtype: str
    """

    return (
        get_config().get(section="SHEETS", option="spreadsheet_id", fallback="").strip()
    )


@dataclass(frozen=True, slots=True)
class RetirementSettings:
    """
    What [RETIREMENT] says, read and checked.

    Grades and dates rather than any dollar figure: the pension is computed
    from the published pay tables, so the only things the operator states are
    the facts a pay table cannot know -- when they leave, what they expect to
    make before then, and the two growth rates a projection has to assume.
    """

    plan: str
    retire_on: str
    #: (grade, effective date) pairs, as written. Grade spelling is checked by
    #: the caller with helpers.dfas.normalize_grade, which owns that question.
    promotions: tuple[tuple[str, str], ...]
    raise_percent: float
    return_percent: float
    monthly_contribution: float
    #: "Source / Account" labels left out of the portfolio half, one per line.
    #: An account with a beneficiary -- a 529 -- is left out without being
    #: listed; this is for the ones the data cannot tell apart, such as a
    #: child's Trump Account kept as a manual account.
    exclude_accounts: tuple[str, ...] = ()
    #: The DoD disability rating a medical retirement is projected at, or None
    #: when no medical scenario is asked for. Setting it is what turns one on.
    disability_percent: float | None = None
    #: When the medical retirement would happen, YYYY-MM-DD. Defaults to
    #: retire_on, which compares the two on the same day.
    medical_retire_on: str = ""
    #: Whether the medical retirement starts on the temporary disability
    #: retired list, which pays at least 50% while on it.
    tdrl: bool = False
    #: Yearly spending to fund in retirement, in retirement-date dollars, or
    #: None when no Monte Carlo is asked for. Setting it is what turns one on.
    target_income: float | None = None
    #: Standard deviation of the yearly return, in percent.
    volatility_percent: float = 15.0
    #: Yearly rise in the target and the pension after retirement, in percent.
    inflation_percent: float = 2.5
    #: Years of retirement the portfolio has to fund the gap for.
    years_in_retirement: int = 30
    #: Paths the simulation runs.
    simulations: int = 5000
    #: ``monthly_contribution = measured``: take the contribution from the
    #: saving Monarch's cash flow shows, rather than from a typed figure.
    measured_contribution: bool = False


def _promotions(raw: str) -> tuple[list[tuple[str, str]], list[str]]:
    """
    Split [RETIREMENT] promotions into (grade, date) pairs.
    :param raw: The option's value, one "GRADE | YYYY-MM-DD" per line
    :return: (the pairs, the lines that could not be read)
    :rtype: tuple[list[tuple[str, str]], list[str]]
    """

    pairs: list[tuple[str, str]] = []
    refused: list[str] = []

    for line in raw.splitlines():
        if not line.strip():
            continue

        fields: list[str] = [field.strip() for field in line.split("|")]

        try:
            if len(fields) != 2 or not fields[0]:
                raise ValueError

            dt.date.fromisoformat(fields[1])

        except ValueError:
            refused.append(line.strip())
            continue

        pairs.append((fields[0], fields[1]))

    return pairs, refused


def _medical(
    text: Callable[[str], str], retire_on: str, problems: list[str]
) -> tuple[float | None, str, bool]:
    """
    Read the medical retirement keys of [RETIREMENT].

    Unlike the growth rates, nothing here has a default to fall back to: a
    rating that does not parse is not some other rating, so the scenario is
    dropped and said, rather than projected at a number nobody wrote.
    :param text: Reads one option, stripped
    :param retire_on: The regular retirement date, the medical date's default
    :param problems: Where anything unusable is named
    :return: (rating or None, medical date, on TDRL)
    :rtype: tuple[float | None, str, bool]
    """

    raw: str = text("disability_percent").rstrip("%").strip()
    medical_on: str = text("medical_retire_on")
    tdrl_raw: str = text("tdrl").lower()

    if not raw:
        if medical_on or tdrl_raw:
            problems.append(
                "medical_retire_on and tdrl mean nothing without "
                "disability_percent; no medical retirement projected"
            )
        return None, "", False

    try:
        rating: float = finite(raw)

    except ValueError:
        problems.append(
            f"disability_percent {raw!r} is not a number; "
            "no medical retirement projected"
        )
        return None, "", False

    if not 0 <= rating <= 100:
        problems.append(
            f"disability_percent {rating:g} is outside 0 to 100; "
            "no medical retirement projected"
        )
        return None, "", False

    try:
        dt.date.fromisoformat(medical_on or retire_on)

    except ValueError:
        problems.append(
            f"medical_retire_on {medical_on!r} is not a YYYY-MM-DD date; "
            "no medical retirement projected"
        )
        return None, "", False

    tdrl: bool = tdrl_raw in ("yes", "true", "on", "1")

    if tdrl_raw and not tdrl and tdrl_raw not in ("no", "false", "off", "0"):
        problems.append(f"tdrl {tdrl_raw!r} is not yes or no; using no")

    return rating, medical_on or retire_on, tdrl


def _target(text: Callable[[str], str], problems: list[str]) -> float | None:
    """
    Read [RETIREMENT] target_income, which switches the Monte Carlo on.

    Like the disability rating, it has nothing to fall back to: odds against
    a target nobody wrote are not an answer to anything, so an unreadable one
    drops the simulation and says so.
    :param text: Reads one option, stripped
    :param problems: Where an unusable value is named
    :return: The target, or None when there is none to use
    :rtype: float | None
    """

    raw: str = text("target_income").lstrip("$").replace(",", "").strip()

    if not raw:
        return None

    try:
        target: float = finite(raw)

    except ValueError:
        problems.append(f"target_income {raw!r} is not a number; no odds projected")
        return None

    if not 0 < target <= 1e8:
        problems.append(
            f"target_income {target:g} is outside 0 to 100,000,000; no odds projected"
        )
        return None

    return target


def get_retirement() -> tuple[RetirementSettings | None, list[str]]:
    """
    The retirement projection's settings, and what in them could not be used.

    None when retire_on is unset, which is how the projection is switched off:
    nothing else in the section means anything without a date to project to.
    Every other key has a default, and a value that does not parse falls back
    to it *and is named* -- a growth rate quietly reset to the default would
    move the projection by a lot while looking like the operator's own number.

    ``promotions`` is list-valued, one "GRADE | YYYY-MM-DD" per indented line.
    :return: (the settings or None, the problems found)
    :rtype: tuple[RetirementSettings | None, list[str]]
    """

    section: str = "RETIREMENT"
    config = get_config()
    problems: list[str] = []

    def text(option: str) -> str:
        return config.get(section=section, option=option, fallback="").strip()

    retire_on: str = text("retire_on")

    if not retire_on:
        return None, problems

    try:
        dt.date.fromisoformat(retire_on)

    except ValueError:
        return None, [f"retire_on {retire_on!r} is not a YYYY-MM-DD date"]

    plan: str = text("plan").lower() or "brs"

    if plan not in ("brs", "high3"):
        problems.append(f"plan {plan!r} is not brs or high3; using brs")
        plan = "brs"

    def number(option: str, default: float, low: float, high: float) -> float:
        raw: str = text(option).rstrip("%")

        if not raw:
            return default

        try:
            value = finite(raw)

        except ValueError:
            problems.append(f"{option} {raw!r} is not a number; using {default:g}")
            return default

        if not low <= value <= high:
            problems.append(
                f"{option} {value:g} is outside {low:g} to {high:g}; using {default:g}"
            )
            return default

        return value

    def whole(option: str, default: int, low: int, high: int) -> int:
        value: float = number(option, default, low, high)

        if value != int(value):
            problems.append(
                f"{option} {value:g} is not a whole number; using {default}"
            )
            return default

        return int(value)

    promotions, refused = _promotions(raw=text("promotions"))
    problems.extend(f"unreadable promotions line, skipped: {r!r}" for r in refused)
    disability, medical_on, tdrl = _medical(
        text=text, retire_on=retire_on, problems=problems
    )
    measured: bool = text("monthly_contribution").lower() == "measured"

    return (
        RetirementSettings(
            plan=plan,
            retire_on=retire_on,
            promotions=tuple(promotions),
            raise_percent=number("raise_percent", 3.0, 0.0, 25.0),
            return_percent=number("return_percent", 6.0, -50.0, 50.0),
            monthly_contribution=(
                0.0 if measured else number("monthly_contribution", 0.0, 0.0, 1e7)
            ),
            exclude_accounts=tuple(
                line.strip()
                for line in text("exclude_accounts").splitlines()
                if line.strip()
            ),
            disability_percent=disability,
            medical_retire_on=medical_on,
            tdrl=tdrl,
            target_income=_target(text=text, problems=problems),
            volatility_percent=number("volatility_percent", 15.0, 0.0, 100.0),
            inflation_percent=number("inflation_percent", 2.5, -10.0, 25.0),
            years_in_retirement=whole("years_in_retirement", 30, 1, 80),
            simulations=whole("simulations", 5000, 100, 100_000),
            measured_contribution=measured,
        ),
        problems,
    )


#: What [ALERTS] notify accepts. Anything else is refused back to "auto" and
#: reported, rather than read as "none": a typo that silently stopped every
#: notification is exactly the muted alarm the section exists to prevent.
ALERT_CHANNELS: frozenset[str] = frozenset({"auto", "macos", "none"})


@dataclass(frozen=True, slots=True)
class AlertSettings:
    """
    What [ALERTS] says, read and checked.

    Thresholds only. Every figure an alert is measured against -- the targets,
    the drift band, the series -- already lives somewhere else, and is read from
    there rather than restated here.
    """

    #: Percent the portfolio total may move between readings; 0 disables.
    portfolio_move: float = 3.0
    #: Percent a position's price may move between snapshots; 0 disables.
    position_move: float = 10.0
    #: Days without a fresh As Of before an account is reported.
    stale_days: int = 7
    #: Whether to report asset classes outside the drift band.
    drift: bool = True
    #: Whether to report a scheduled step that failed or needs a sign-in.
    runs: bool = True
    #: Days a still-true alert stays quiet after it was posted; 0 never holds.
    repeat_days: int = 7
    #: "auto", "macos" or "none".
    notify: str = "auto"
    #: Whether a notification may carry dollar amounts and account names.
    show_details: bool = False


def get_alerts() -> tuple[AlertSettings, list[str]]:
    """
    The [ALERTS] thresholds, each one checked and defaulted on its own.

    One bad value costs that value, not the section. A typo in one threshold
    that switched off every alert would be the quietest failure this tool could
    have, so each is refused back to its default and named, and the caller
    prints the names.
    :return: (the settings, the values that were refused)
    :rtype: tuple[AlertSettings, list[str]]
    """

    config: configparser.ConfigParser = get_config()
    default: AlertSettings = AlertSettings()
    problems: list[str] = []

    def text(option: str) -> str:
        return config.get(section="ALERTS", option=option, fallback="").strip()

    def number(option: str, fallback: float, high: float) -> float:
        raw: str = text(option).rstrip("%")

        if not raw:
            return fallback

        try:
            value: float = finite(raw)

        except ValueError:
            problems.append(f"{option} {raw!r} is not a number; using {fallback:g}")
            return fallback

        if not 0.0 <= value <= high:
            problems.append(
                f"{option} {value:g} is outside 0 to {high:g}; using {fallback:g}"
            )
            return fallback

        return value

    def flag(option: str, fallback: bool) -> bool:
        raw: str = text(option).lower()

        if not raw:
            return fallback

        if raw in configparser.ConfigParser.BOOLEAN_STATES:
            return configparser.ConfigParser.BOOLEAN_STATES[raw]

        problems.append(f"{option} {raw!r} is not true or false; using {fallback}")
        return fallback

    notify: str = text("notify").lower() or default.notify

    if notify not in ALERT_CHANNELS:
        problems.append(
            f"notify {notify!r} is not one of {', '.join(sorted(ALERT_CHANNELS))}; "
            f"using {default.notify}"
        )
        notify = default.notify

    return (
        AlertSettings(
            portfolio_move=number("portfolio_move", default.portfolio_move, 100.0),
            position_move=number("position_move", default.position_move, 100.0),
            stale_days=int(number("stale_days", default.stale_days, 3650.0)),
            drift=flag("drift", default.drift),
            runs=flag("runs", default.runs),
            repeat_days=int(number("repeat_days", default.repeat_days, 3650.0)),
            notify=notify,
            show_details=flag("show_details", default.show_details),
        ),
        problems,
    )


@dataclass(frozen=True, slots=True)
class BackupSettings:
    """What [BACKUP] says, read and checked."""

    #: age X25519 public keys, each one able to open every archive.
    recipients: tuple[str, ...] = ()
    #: Where archives are written and pruned.
    directory: Path = stonksmith_path / "backups"
    #: Days, ISO weeks and months to keep the newest archive from.
    keep_daily: int = 7
    keep_weekly: int = 4
    keep_monthly: int = 12


def get_backup() -> tuple[BackupSettings, list[str]]:
    """
    The [BACKUP] settings, each one checked and defaulted on its own.

    A recipient that will not parse as an age public key is refused and named
    rather than dropped: encrypting to the keys that remain would still
    succeed, and the archive would then open only for somebody else's key.
    :return: (the settings, the lines and values that were refused)
    :rtype: tuple[BackupSettings, list[str]]
    """

    # Imported here so that reading any other option does not load the Rust
    # extension.
    import pyrage
    from pyrage import x25519

    config: configparser.ConfigParser = get_config()
    default: BackupSettings = BackupSettings()
    problems: list[str] = []

    def text(option: str) -> str:
        return config.get(section="BACKUP", option=option, fallback="").strip()

    recipients: list[str] = []

    for line in text("recipients").splitlines():
        key: str = line.strip()

        if not key:
            continue

        try:
            x25519.Recipient.from_str(key)

        except pyrage.RecipientError:
            problems.append(f"recipients line {key[:16]!r}... is not an age public key")
            continue

        recipients.append(key)

    directory: Path = default.directory
    raw_directory: str = text("directory")

    if raw_directory:
        expanded: Path = Path(raw_directory).expanduser()

        if expanded.is_absolute():
            directory = expanded

        else:
            # Relative to what? Under launchd the working directory is /, so a
            # relative path would land somewhere nobody looks.
            problems.append(
                f"directory {raw_directory!r} is not an absolute path; using "
                f"{default.directory}"
            )

    def count(option: str, fallback: int) -> int:
        raw: str = text(option)

        if not raw:
            return fallback

        if not raw.isdigit() or int(raw) > 3650:
            problems.append(f"{option} {raw!r} is not 0 to 3650; using {fallback}")
            return fallback

        return int(raw)

    return (
        BackupSettings(
            recipients=tuple(recipients),
            directory=directory,
            keep_daily=count("keep_daily", default.keep_daily),
            keep_weekly=count("keep_weekly", default.keep_weekly),
            keep_monthly=count("keep_monthly", default.keep_monthly),
        ),
        problems,
    )
