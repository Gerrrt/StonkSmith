"""
Manual broker class: accounts you can see but cannot scrape.

The second broker here that authenticates with nothing, and for a different
reason from the first. TSP has no login because it does not need one -- a
balance is units times a published price and both halves are public. This one
has no login because there is nothing to log in to that a program can reach: a
plan portal with no API, no scrapeable page and no export, whose only way out is
a transfer that has not opened yet.

Leaving such an account out is the option that looks safest and is not. Every
total the workspace produces is then short by its value while looking complete,
which is the failure this project keeps designing against -- and unlike a broker
that breaks, nothing ever says so.

**What the operator supplies is a unit count, never a balance.** The [TSP]
config comment states the rule in one line: a balance is true for one day, so
storing it would leave a value that silently rots. Units move only when money
goes in or out, so an account nobody is funding has a count that stays exactly
right while its value moves daily with the market. That is the whole trade --
one hand-typed number that does not decay, against a published price that does
the decaying for it.

What it costs: a contribution nobody types in leaves the mark short by exactly
that contribution, bounded and self-correcting the moment the count is updated.
``units_as_of`` rides on every mark so a reader can judge how much room that
leaves, the same way TSP's does.

BrokerLoader imports this file by path and reads the module-level ``Broker``
alias at the bottom, so imports here must be absolute: the module is executed
under the synthetic name "broker" with no package.
"""

import datetime as dt
from pathlib import Path
from typing import Any

from requests import Response
from requests.exceptions import RequestException

from stonksmith.etc.api_connection import ApiConnection
from stonksmith.etc.config import (
    ManualContribution,
    ManualHolding,
    get_manual_accounts,
    get_manual_contributions,
    manual_holdings_by_account,
)
from stonksmith.etc.logger import StonkSmithAdapter
from stonksmith.helpers.quotes import QuotesUnavailable, close_on, daily_closes

#: Matches the directory name, which is also the <name>.db stem and the CLI
#: subcommand.
BROKER_NAME = "manual"

#: Where published closes come from. One symbol at a time and a year of
#: history: a quarter was enough to find today's price after a long break, but
#: a recurring contribution is priced at the close on the day it posted, and a
#: unit count six months old needs six months of closes to price what went in
#: since. A month outside the window is skipped and said, never counted at zero.
#: The same feed `helpers.quotes` parses, deliberately: two brokers valuing
#: positions from two different price sources would disagree about the same
#: fund on the same day.
QUOTE_URL = (
    "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval=1d&range=1y"
)

#: Be identifiable. Same shape as the TSP broker's, and on the same
#: reasoning: this is public data and there is no reason to be coy about who is
#: asking for it.
QUOTE_USER_AGENT = (
    "Mozilla/5.0 (compatible; stonksmith/0.1.0; +https://github.com/Gerrrt/StonkSmith)"
)

#: How long to wait for one symbol's prices.
QUOTE_TIMEOUT_SECONDS = 20

#: How stale the newest close may be before the run says so. A long weekend plus
#: a holiday is the widest ordinary gap.
PRICE_STALE_DAYS = 5

SETUP_HINT = (
    "Add a [MANUAL] section to ~/.stonksmith/stonksmith.conf with one "
    '"Name | SYMBOL | units | units_as_of" line per holding -- for example '
    '"Sam Custodial | SPYM | 2.000000 | 2026-08-10". Lines sharing a name are '
    "one account. A fifth field may carry what was paid, so the account reports "
    "a gain rather than a dash. To turn a balance into a unit count, "
    "divide it by that day's close: a balance is units x price, so "
    "the division inverts it exactly."
)


class Manual(ApiConnection):
    """
    Accounts valued from a hand-kept unit count and a published price.
    """

    session_label = "public data"

    def __init__(self) -> None:
        super().__init__()
        self.broker = "Manual"
        self.name = "Manual"
        #: One entry per symbol held. Entries sharing a name are one account.
        self.accounts: list[ManualHolding] = []
        #: The [MANUAL] accounts lines that would not parse. The module reads
        #: it: with a line missing, an account no line names proves nothing.
        self.refused: list[str] = []
        #: Recurring deposits by account name, for the accounts that have one.
        self.contributions: dict[str, ManualContribution] = {}
        #: Symbol to its published closes. One entry per distinct symbol rather
        #: than per account, so two accounts holding the same fund cost one
        #: request and are guaranteed to be marked at the same price.
        self.prices: dict[str, dict[dt.date, float]] = {}
        self.price_dates: dict[str, dt.date] = {}

    def broker_logger(self) -> None:
        """
        Set up logger for the manual broker class.
        :return: None
        :rtype: None
        """

        self.logger = StonkSmithAdapter(
            extra={"broker": "Manual", "username": self.username},
            logger=self.logger.logger,
        )

    def create_conn_obj(self) -> bool:
        """
        Read the configured accounts and load a price for each symbol.

        Reports its own failure: broker_flow() prints nothing for a False
        return, so a quiet one would produce a run that does nothing and says
        nothing about why.
        :return: True when at least one account can be valued
        :rtype: bool
        """

        self.accounts, self.refused = get_manual_accounts()

        for line in self.refused:
            # Named rather than counted. This is hand-typed configuration for
            # an account no source will ever correct, so a line that did not
            # parse has to be distinguishable from no configuration at all --
            # otherwise a mistyped account is indistinguishable from one nobody
            # added.
            self.logger.fail(
                msg=(
                    f"Unreadable [MANUAL] line, skipped: {line!r}. Expected "
                    '"Name | SYMBOL | units | units_as_of | cost", the cost '
                    "optional, and each symbol once per account."
                )
            )

        if not self.accounts:
            self.logger.fail(msg=f"No manual accounts configured. {SETUP_HINT}")
            return False

        self.contributions = self.read_contributions()

        local: str = str(object=getattr(self.args, "prices", "") or "")
        symbols: list[str] = sorted({held.symbol for held in self.accounts})

        # --prices names one payload and a payload carries one symbol's closes.
        # With two symbols configured, the loop below would read that same file
        # for each of them and mark a fund at another fund's price -- a mark
        # that is wrong by however far the two have diverged, written without a
        # word of complaint. Refused rather than warned about: the warning would
        # scroll past and the wrong number would stay in the database.
        if local and len(symbols) > 1:
            self.logger.fail(
                msg=(
                    f"--prices names one file and {len(symbols)} symbols are "
                    f"configured ({', '.join(symbols)}). It cannot say which "
                    "fund the closes belong to, and applying them to all of "
                    "them would price each at another's price. Drop the flag "
                    "to fetch each symbol, or configure one symbol at a time."
                )
            )
            return False

        for symbol in symbols:
            loaded: dict[dt.date, float] | None = (
                self.read_local(path=local)
                if local
                else self.fetch_quotes(symbol=symbol)
            )

            if loaded:
                self.prices[symbol] = loaded

        if not self.prices:
            self.logger.fail(msg="No prices could be loaded for any configured symbol.")
            return False

        self.client = self.prices
        return True

    def read_contributions(self) -> dict[str, ManualContribution]:
        """
        The recurring deposits that name an account this run will value.

        Both kinds of bad line are said out loud, because both leave the mark
        short in a way the number cannot show: an unreadable line and a line
        naming an account that is not configured -- a renamed account, most
        likely -- each cost that account its estimate, and an estimate that
        silently stops is a total that silently drifts low.
        :return: Contributions keyed by account name, for configured accounts only
        :rtype: dict[str, ManualContribution]
        """

        found, refused = get_manual_contributions()

        for line in refused:
            self.logger.fail(
                msg=(
                    f"Unreadable [MANUAL] contributions line, skipped: {line!r}. "
                    'Expected "Name | amount | day", the day optional.'
                )
            )

        names: set[str] = {held.name for held in self.accounts}

        for name in sorted(set(found) - names):
            self.logger.fail(
                msg=(
                    f"[MANUAL] contributions names {name!r}, which is not a "
                    "configured account, so no deposits are estimated for it. "
                    "The name must match [MANUAL] accounts exactly."
                )
            )

        return {name: one for name, one in found.items() if name in names}

    def read_local(self, path: str) -> dict[dt.date, float] | None:
        """
        Parse a chart payload already on disk.

        The offline path, and the one that works when the quote feed is
        unreachable from wherever StonkSmith runs -- the same escape hatch TSP's
        --prices provides.
        :param path: Path given to the flag
        :return: Parsed closes, or None when the file could not be read
        :rtype: dict[dt.date, float] | None
        """

        try:
            return daily_closes(payload=Path(path).expanduser().read_text("utf-8"))

        except OSError as e:
            self.logger.fail(msg=f"Could not read the price file: {e}")
            return None

        except QuotesUnavailable as e:
            self.logger.fail(msg=f"The price file carried no usable closes: {e}")
            return None

    def fetch_quotes(self, symbol: str) -> dict[dt.date, float] | None:
        """
        Download published closes for one symbol.

        One symbol's failure is reported and dropped rather than taking the run
        down: a workspace with three manual accounts should still mark the two
        whose funds answered.
        :param symbol: The fund's ticker
        :return: Parsed closes, or None when they could not be had
        :rtype: dict[dt.date, float] | None
        """

        try:
            response: Response = self.session.get(
                url=QUOTE_URL.format(symbol=symbol),
                headers={"User-Agent": QUOTE_USER_AGENT},
                timeout=QUOTE_TIMEOUT_SECONDS,
            )
            response.raise_for_status()

            return daily_closes(payload=response.text)

        except QuotesUnavailable as e:
            self.logger.fail(msg=f"No prices for {symbol}: {e}")
            return None

        except RequestException as e:
            self.logger.fail(msg=f"Could not fetch prices for {symbol}: {e}")
            return None

    def verify_access(self) -> bool:
        """
        Confirm every configured account has a price to be valued at.

        The one failure that would otherwise reach the module and be written as
        an account worth nothing -- a number, rather than an error, and one that
        would drag a real balance to zero in the net worth series. An account
        holding several symbols needs a price for every one of them: a total
        short by one holding is the same false drop, only smaller.
        :return: True when at least one account can be valued
        :rtype: bool
        """

        today: dt.date = dt.datetime.now(tz=dt.UTC).date()
        valuable: int = 0

        for name, holdings in manual_holdings_by_account(self.accounts).items():
            found = {
                held.symbol: close_on(
                    prices=self.prices.get(held.symbol, {}), day=today
                )
                for held in holdings
            }
            missing: list[str] = [repr(s) for s, close in found.items() if not close]

            if missing:
                self.logger.fail(
                    msg=(
                        f"No published close for {', '.join(missing)}, so "
                        f"{name!r} cannot be valued and is skipped."
                    )
                )
                continue

            for held in holdings:
                close = found[held.symbol]

                if close is not None:
                    self.report_price(held=held, close=close, today=today)

            valuable += 1

        return valuable > 0

    def report_price(
        self, held: ManualHolding, close: tuple[dt.date, float], today: dt.date
    ) -> None:
        """
        Say what one holding will be marked at, and how old that price is.
        :param held: The holding
        :param close: Its (price date, close)
        :param today: The run date
        :return: None
        """

        when, price = close
        self.price_dates[held.symbol] = when
        age: int = (today - when).days

        if age > PRICE_STALE_DAYS:
            # Not fatal: an old close still values the account correctly as
            # of its own date, and saying so beats refusing to run.
            self.logger.highlight(
                msg=(
                    f"Newest {held.symbol} close is {when} ({age} days old). "
                    f"{held.name} will be marked as of that date."
                )
            )

        self.logger.success(
            msg=(
                f"{held.name}: {held.units:,.6f} {held.symbol} at "
                f"${price:,.4f} as of {when}, units as of {held.units_as_of}"
            )
        )

    def priced(self, held: ManualHolding, day: dt.date) -> tuple[dt.date, float] | None:
        """
        The close this account should be marked at.
        :param held: The configured account
        :param day: The date wanted
        :return: (price date, close), or None when nothing was published
        :rtype: tuple[dt.date, float] | None
        """

        return close_on(prices=self.prices.get(held.symbol, {}), day=day)

    def login(self) -> bool:
        """
        There is nothing to log in to. Kept explicit rather than inherited so
        the absence reads as a decision rather than an omission.
        :return: True
        :rtype: bool
        """

        return True

    def teardown(self) -> None:
        """Nothing is held open."""


#: BrokerLoader reads this off the path-loaded module, so the class name is free
#: to diverge from the directory name.
Broker: Any = Manual
