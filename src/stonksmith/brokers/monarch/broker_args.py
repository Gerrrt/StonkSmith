"""
Defines the command line arguments for the Monarch broker.
"""

from argparse import (
    ArgumentParser,
    _ArgumentGroup,  # pyright: ignore
    _SubParsersAction,  # pyright: ignore
)

#: Monarch refreshes an institution several times a day; three days without a
#: sync is a connection that has stopped, not one that is merely between runs.
#: The same ceiling the SnapTrade broker uses, for the same reason.
DEFAULT_MAX_AGE_DAYS = 3

#: The loopback port the browser sign-in returns to. Registered with Monarch as
#: part of the redirect URI, so it is fixed rather than picked at random.
DEFAULT_PORT = 8765


def broker_args(
    subparsers: _SubParsersAction[ArgumentParser],
    std_parser: ArgumentParser,
    module_parser: ArgumentParser,
) -> _SubParsersAction[ArgumentParser]:
    """
    Add Monarch arguments to the CLI.
    :param subparsers: The subparsers action to add the broker parser to
    :param std_parser: The standard parser with common arguments
    :param module_parser: The module parser with module-specific arguments
    :return: The updated subparsers action with the monarch parser added
    :rtype: _SubParsersAction[ArgumentParser]
    """

    parser: ArgumentParser = subparsers.add_parser(
        name="monarch",
        help="Accounts Monarch Money aggregates, via its official MCP connector",
        parents=[std_parser, module_parser],
    )

    group: _ArgumentGroup = parser.add_argument_group(title="Monarch Options")

    # Only flags that are actually consumed belong here.
    group.add_argument(
        "--sign-in",
        action="store_true",
        help=(
            "Sign in to Monarch in a browser and store the result in the OS "
            "keyring. Once, by hand; a scheduled run never opens a browser"
        ),
    )

    group.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=(
            "Loopback port the browser sign-in returns to "
            f"(default: {DEFAULT_PORT}). Only read with --sign-in"
        ),
    )

    group.add_argument(
        "--max-age-days",
        type=int,
        default=DEFAULT_MAX_AGE_DAYS,
        help=(
            "Skip an account Monarch has not synced in this many days "
            f"(default: {DEFAULT_MAX_AGE_DAYS})"
        ),
    )

    group.add_argument(
        "--allow-stale",
        action="store_true",
        help="Sync accounts that failed the freshness check anyway",
    )

    return subparsers
