"""
Cli module for arguments
"""

import sys
from argparse import (
    SUPPRESS,
    ArgumentParser,
    Namespace,
    RawTextHelpFormatter,
    _ArgumentGroup,  # pyright: ignore
    _SubParsersAction,  # pyright: ignore
)
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as installed_version
from types import ModuleType

from stonksmith.etc.logger import stonksmith_logger
from stonksmith.helpers.logger import highlight
from stonksmith.loaders.brokerloader import BrokerInfo, BrokerLoader

#: What --version says when the version cannot be established. Not a number:
#: every number this could fall back to would be a guess presented as a fact,
#: and a version is only worth printing if it is the one actually running.
UNKNOWN_VERSION: str = "unknown"

#: The release's name, and the one part of the banner still written by hand.
#: A codename is not derivable from anything -- there is no metadata field to
#: read one out of -- so it stays here, where it is the only thing to keep in
#: step.
#:
#: It moves with the minor version. 0.2.0 was the first release to set a name
#: under that rule and 0.3.0 the first to move one -- "Forrest Gump" stood through
#: 0.1.0 and 0.1.1 while this comment already called it the release's name, so the
#: line described a convention that had not started yet. 0.4.0 was the second move,
#: which is the point at which it is a convention rather than a coincidence.
#:
#: **0.5.0 did not move it**, and that is the whole argument for the gate that now
#: exists. This paragraph was the only statement of the rule anywhere, and a
#: comment cannot fail a build: 0.5.0 shipped reusing "Ford Prefect" with every
#: check green, because the checks compared the README's copy against this value
#: and so agreed with each other whatever it said. The name is on PyPI and a
#: version number is spent, so it is recorded rather than repaired --
#: tests/test_version_single_source.py holds the released history and refuses a
#: reuse that is not written down as one.
#:
#: README.md quotes the banner and so states this name a second time. That copy
#: used to go stale silently; tests/test_version_single_source.py now holds it to
#: this one, which is the only reason it is safe to keep both.
CODENAME: str = "Felicity Smoak"

#: Brokers that used to ship, and what reads their accounts now. Without this,
#: `stonksmith ally` in a crontab written before 2.0 fails as argparse's
#: "invalid choice" -- a message that reads like a typo rather than a removal,
#: and says nothing about where the account went. A broker of your own under
#: ~/.stonksmith/brokers with one of these names is still discovered and runs;
#: this only speaks when nothing answers to the name.
RETIRED_BROKERS: dict[str, str] = {
    "ally": (
        "The ally broker was removed in 2.0. Ally Invest is read by the monarch "
        "broker now, through Monarch's official connector; README.md, "
        "'Upgrading to 2.0', has the steps, including moving ally.db out of "
        "the workspace."
    ),
    "fidelity": (
        "The fidelity broker was removed in 1.0. Fidelity accounts are read by "
        "the snaptrade broker; see docs/brokers.md, 'When two brokers can reach "
        "the same account'."
    ),
}


def retired_broker(argv: list[str], available: set[str]) -> str | None:
    """
    What to say when the broker asked for is one that no longer ships.

    The broker is the first argument that is not a flag: every option the
    top-level parser takes is a bare switch, so nothing before the broker name
    carries a value that could be mistaken for one.
    :param argv: The arguments after the program name
    :param available: The broker names that registered a subparser this run
    :return: The removal notice, or None when the name is not a retired one
    :rtype: str | None
    """

    for arg in argv:
        if arg.startswith("-"):
            continue

        if arg in available:
            return None

        return RETIRED_BROKERS.get(arg)

    return None


def get_version() -> str:
    """
    The running version, read from the installed distribution.

    Read rather than written, because it used to be written twice: a literal in
    this file beside the one in pyproject.toml, agreeing by luck and checked by
    nothing. Two copies of one fact is the shape of bug this project keeps
    finding, and this one was quiet in the worst way -- a --version that is wrong
    reports it confidently, and the number is what somebody correlates a strange
    database or sheet against.

    pyproject.toml is now the single source, and this is a read of what was built
    from it. That makes a stale install visible rather than invisible: the two
    disagreeing means the venv is behind the file, which is worth knowing and is
    what tests/test_version_single_source.py checks.
    :return: The installed version, or UNKNOWN_VERSION when there is none
    :rtype: str
    """

    try:
        return installed_version(distribution_name="stonksmith")

    except PackageNotFoundError:
        # Running from a source tree that was never installed -- python
        # src/stonksmith/main.py rather than uv run. There is no metadata to read
        # and nothing to guess.
        return UNKNOWN_VERSION


def gen_cli_args() -> Namespace:
    """
    Generate CLI arguments
    :return: Parsed arguments
    :rtype: argparse.Namespace
    """

    version: str = get_version()
    codename: str = CODENAME

    parser = ArgumentParser(
        description=rf"""
==================================================
__ _               _     __           _ _   _
/ _\ |_ ___  _ __ | | __/ _\_ __ ___ (_) |_| |__
\ \| __/ _ \| '_ \| |/ /\ \| '_ ` _ \| | __| '__
_\ \ || (_) | | | |   < _\ \ | | | | | | |_| | | |
\__/\__\___/|_| |_|_|\_\___/_| |_| |_|_|\__|_| |_|

==================================================
        Aggregate everything in one dashboard
        Written by: @Gerrrt

{highlight(text="Version", color="red")} : {highlight(text=version)}
{highlight(text="Codename", color="red")}: {highlight(text=codename)}
""",
        formatter_class=RawTextHelpFormatter,
    )

    parser.add_argument("--verbose", action="store_true", help="Enable verbose output")
    parser.add_argument(
        "--debug", action="store_true", help="Enable debug level information"
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Report failures only; say nothing about a run that worked",
    )
    parser.add_argument(
        "--no-sheet",
        action="store_true",
        help=(
            "Skip this run's Google Sheets refresh. Every broker rewrites the "
            "whole sheet, so a batch that runs several back to back rewrites it "
            "several times over and can exhaust the per-minute write quota; "
            "`stonksmithdb sheet` afterwards renders all of them once"
        ),
    )
    parser.add_argument(
        "--version", action="version", version=f"{version} - {codename}"
    )

    module_parser = ArgumentParser(add_help=False)
    module_group: _ArgumentGroup = module_parser.add_argument_group(
        title="Module Options"
    )

    module_group.add_argument(
        "-M",
        "--module",
        action="append",
        metavar="MODULE",
        help="Module Name",
    )

    module_group.add_argument(
        "-o",
        metavar="MODULE_OPTION",
        nargs="+",
        default=[],
        dest="module_option",
        help="Module Options",
    )
    module_group.add_argument(
        "-L",
        "--list-modules",
        action="store_true",
        help="List available modules",
    )
    module_group.add_argument(
        "--options",
        dest="show_module_options",
        action="store_true",
        help="Display module options",
    )

    std_parser = ArgumentParser(add_help=False)
    std_parser.add_argument(
        "-id",
        metavar="CRED_ID",
        nargs="+",
        default=[],
        type=str,
        dest="cred_id",
        help="database credential ID(s) to use for authentication",
    )
    std_parser.add_argument(
        "--log",
        metavar="LOG",
        help="Export result into a custom file",
    )
    std_parser.add_argument(
        "--module-run-markers",
        action="store_true",
        help="Show start/finish markers around module execution",
    )

    # --verbose, --debug and --quiet are declared on the top-level parser too,
    # so they work on either side of the broker name: `stonksmith --verbose
    # tsp` and `stonksmith tsp --verbose` both do the same thing. Only
    # the former used to parse, which reads as arbitrary next to -M/-u/-p/-id,
    # which only work after it.
    #
    # SUPPRESS is what makes that safe. With a normal `default=False` this
    # parser would set verbose=False whenever the flag was absent here --
    # overwriting a --verbose that had already been parsed before the broker
    # name, and silently turning it off. SUPPRESS leaves the attribute alone
    # unless the flag is actually given.
    for flag, flag_help in (
        ("--verbose", "Enable verbose output"),
        ("--debug", "Enable debug level information"),
        ("--quiet", "Report failures only; say nothing about a run that worked"),
        ("--no-sheet", "Skip this run's Google Sheets refresh"),
    ):
        std_parser.add_argument(
            flag,
            action="store_true",
            default=SUPPRESS,
            help=flag_help,
        )

    auth_group: _ArgumentGroup = std_parser.add_argument_group(title="Authentication")
    auth_group.add_argument(
        "-u",
        metavar="USERNAME",
        dest="username",
        nargs="+",
        default=[],
        help="Username to use for authentication",
    )
    auth_group.add_argument(
        "-p",
        metavar="PASSWORD",
        dest="password",
        nargs="+",
        default=[],
        help="Password to use for authentication",
    )

    subparsers: _SubParsersAction[ArgumentParser] = parser.add_subparsers(
        title="Brokers", dest="broker", description="Available Brokers"
    )

    broker_loader = BrokerLoader()
    brokers: dict[str, BrokerInfo] = broker_loader.get_brokers()

    for broker_name, info in brokers.items():
        if "argspath" in info:
            # Deliberately broad. This loop runs before any command is dispatched,
            # so anything a broker raises here reaches every invocation of the
            # tool -- a narrower catch let one half-finished broker under
            # ~/.stonksmith/brokers take down --version and --help too. A broker
            # that cannot register its arguments registers no subparser: it is
            # simply unavailable, and the rest still work.
            try:
                broker_module: ModuleType | None = broker_loader.load_broker(
                    broker_path=info["argspath"],
                    label=f"Broker '{broker_name}'",
                )
                if broker_module is None:
                    # load_broker() has already said which broker and why.
                    continue

                broker_module.broker_args(subparsers, std_parser, module_parser)

            except Exception as e:
                stonksmith_logger.fail(
                    msg=(
                        f"Broker '{broker_name}' could not register its arguments "
                        f"and is unavailable this run: {type(e).__name__}: {e}"
                    ),
                )

    # Outside the loop: a bare invocation must print help even when no broker
    # registered a subparser.
    if len(sys.argv) == 1:
        parser.print_help()
        raise SystemExit(0)

    notice: str | None = retired_broker(
        argv=sys.argv[1:], available=set(subparsers.choices)
    )

    if notice is not None:
        # parser.error() rather than a log line: the same exit status 2 an
        # unknown broker always had, so a wrapper keyed on it behaves the same.
        parser.error(notice)

    return parser.parse_args()
