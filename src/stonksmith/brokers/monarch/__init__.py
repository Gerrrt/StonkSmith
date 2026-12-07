"""Monarch broker package: what Monarch aggregates, read through its MCP connector.

``broker.py`` holds the connection class and ``broker_args.py`` is loaded by
BrokerLoader by path. There is no ``database.py`` or ``db_navigator.py``:
BrokerLoader falls back to ``etc.broker_db.BrokerDatabase`` and
``etc.broker_nav.BrokerNavigator``.

The inherited ``credentials`` table goes unused. Monarch is signed in to once,
in a browser, with ``--sign-in``; the OAuth tokens that produces live in the OS
keyring, never in a database or the config file.

``MonarchBroker`` is exported lazily, on the reasoning the TSP package records.
"""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from stonksmith.brokers.monarch.broker import MonarchBroker

__all__ = ["MonarchBroker"]


def __getattr__(name: str) -> Any:
    """Resolve ``MonarchBroker`` on first access (PEP 562)."""

    if name == "MonarchBroker":
        from stonksmith.brokers.monarch.broker import MonarchBroker as _MonarchBroker

        return _MonarchBroker

    msg = f"module {__name__!r} has no attribute {name!r}"
    raise AttributeError(msg)
