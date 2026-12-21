# StonkSmith

StonkSmith pulls every investment account you own into one place. Brokerages
through SnapTrade, Ally Invest through Monarch, a Schwab 529 plan, the TSP, and
accounts with no API at all are read into local SQLite databases on your own
machine. From there it writes one Google Sheet, renders a morning brief of what
changed, and answers the questions no single app can: what you hold across
every account, what it costs, what is stale, and what to harvest.

It runs on your machine and keeps your data there. Credentials live in the OS
keyring, never in a file.

![The morning brief, rendered from the demo's invented household](../images/brief-demo.png)

*The morning brief, from `stonksmith-demo`. Every figure is invented.*

The same household's [cash flow](../cashflow.md), month by month from Monarch,
and its [retirement projection](../retirement.md): the pension, the portfolio
and the odds the two last, with a medical retirement set beside the regular one.

![stonksmithdb cashflow, run against the demo's invented household](../images/cashflow-demo.png)

![stonksmithdb retirement, run against the demo's invented household](../images/retirement-demo.png)

## Where to start

| Page | What it covers |
| --- | --- |
| [Install](install.md) | Python, uv, and the two ways to install |
| [Quickstart](quickstart.md) | The demo, your first workspace, your first sync |
| [Commands](commands.md) | Every command, with a page for each that needs one |
| [Configuration](../../src/stonksmith/etc/stonksmith.conf) | Every option in `stonksmith.conf`, with the comment that explains it |
| [Security](../../SECURITY.md) | What is protected and how, and how to report a vulnerability |

The source, the issue tracker and the changelog are on
[GitHub](https://github.com/Gerrrt/StonkSmith).
