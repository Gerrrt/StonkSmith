# Install

StonkSmith needs **Python 3.14** and [uv](https://docs.astral.sh/uv/). Nothing
else: no broker drives a browser, so there is no browser runtime to install.

## From PyPI

```bash
uv tool install stonksmith
```

That puts three commands on your `PATH`:

| Command | What it does |
| --- | --- |
| `stonksmith` | Runs a broker: logs in, reads your accounts, writes them to the database |
| `stonksmithdb` | Everything that works from the databases: the shell, the sheet, the brief, the reports, backups |
| `stonksmith-demo` | The whole tool against an invented household, with nothing of yours touched |

Upgrade with `uv tool upgrade stonksmith`. From a clone, upgrading is
`git pull && uv sync`.

## From a clone

Clone it if you want to change anything, or to use the helper scripts under
`scripts/` (the SnapTrade key registration and the scheduling files live
there):

```bash
git clone https://github.com/Gerrrt/StonkSmith.git
cd StonkSmith
uv sync
```

Run every command through `uv run` from the clone: `uv run stonksmith ...`,
`uv run stonksmithdb ...`. The rest of this site writes them that way. If you
installed from PyPI, drop the `uv run`.

Both ways are supported; see
[*Supported versions*](../../SECURITY.md#supported-versions).

## Checking a release

Every release is built by GitHub Actions and signed with SLSA build
provenance. To check that a wheel you downloaded is the one the release
workflow built:

```bash
gh attestation verify stonksmith-<version>-py3-none-any.whl --repo Gerrrt/StonkSmith
```

[*Supply chain*](../../SECURITY.md#supply-chain) has what else is signed and
how.

## Upgrading from 1.x

2.0 removed the `ally` broker; Ally Invest is read through Monarch now. The
[upgrade checklist](../../README.md#upgrading-to-20) is five steps.

Next: the [Quickstart](quickstart.md).
