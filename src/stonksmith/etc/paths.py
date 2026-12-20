"""
paths.py: module to define default paths

This module only *names* paths. It deliberately creates nothing: importing it
used to mkdir into the user's home directory, so merely importing any part of
StonkSmith -- in a test, a REPL, or an editor's autocomplete -- mutated the real
filesystem. etc.tool_setup.setup_tool() is the one place that creates them.
"""

from pathlib import Path

paths_parent: Path = Path(__file__).resolve().parent
package_root: Path = Path(paths_parent).parent
data_path: Path = package_root / "data"
etc_path: Path = package_root / "etc"

stonksmith_path = Path("~/.stonksmith").expanduser()
# Logs belong with the rest of the user's state, not inside the installed
# package. setup_tool() already creates ~/.stonksmith/logs.
logs_path: Path = stonksmith_path / "logs"
home_path = Path("~").expanduser()
ws_path: Path = stonksmith_path / "workspaces"
#: Where the removed browser layer kept its sessions, profiles and traces.
#: Nothing writes here since 2.0; setup_tool() only keeps an old one 0700 and
#: names it so the operator can delete it.
retired_browser_path: Path = stonksmith_path / "playwright"
workspace_dir: Path = ws_path
cert_path: Path = stonksmith_path / "stonksmith.pem"
config_path: Path = stonksmith_path / "stonksmith.conf"
#: Where the morning brief is written. One rendered file per day it ran.
reports_path: Path = stonksmith_path / "reports"
#: What the last brief was shown, so the next one can say what changed.
baseline_path: Path = stonksmith_path / "brief_baseline.json"
#: What each held symbol pays per share, so the brief need not reach the network.
dividends_path: Path = stonksmith_path / "dividends.json"
#: Which alerts have been posted and when, so a standing one is not re-posted
#: every night. Holds account keys, so it is written owner-only like the rest.
alerts_path: Path = stonksmith_path / "alerts.json"
#: How each scheduled step went the last time it ran, and what a person has to
#: do before a failing one can work again. Read by `alerts`; can name accounts.
health_path: Path = stonksmith_path / "health.json"
#: Where `stonksmithdb wealthfolio` writes by default. Created on demand,
#: owner-only, because every file in it states positions and balances.
wealthfolio_path: Path = stonksmith_path / "exports" / "wealthfolio"
token_path: Path = home_path / "token.json"
creds_path: Path = home_path / "credentials.json"

#: Directories setup_tool() creates. Kept here so the list lives with the paths.
#:
#: Every one is under the home directory. There used to be a fourth, a fixed
#: /tmp/stonksmith_hosted that nothing ever wrote to: a predictable name in a
#: world-writable directory is one another local user can create first, and
#: then mkdir(exist_ok=True) accepts their directory while restrict_dir()'s
#: chmod fails quietly on it -- or follows their symlink to chmod something of
#: yours. A directory with no reader and no writer is all risk and no use.
#:
#: reports/ belongs here rather than in tool_setup's second list for the reason
#: that list's comment gives: every rendered brief states the portfolio total,
#: every account's value and every position behind them, which is the same
#: information the databases hold. The directory mode is what covers a file
#: written before a later run could restrict it.
managed_dirs: tuple[Path, ...] = (stonksmith_path, ws_path, reports_path)
