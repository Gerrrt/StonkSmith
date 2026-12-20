# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""Read each month's income, spending and net worth from Monarch.

Three reads, all through the Monarch broker's read-only grant: income by month,
spending by month and category group, and Monarch's monthly net-worth readings.
They land in three tables of the Monarch database (see etc/cashflow.py), and
`stonksmithdb cashflow` and `stonksmithdb retirement` read them from there,
offline.

The hazards, in the order they bite:

* A month in progress is half a month. It is stored marked incomplete, and no
  average counts it.
* A month neither read mentions is not a month of zeros. It is left out, and
  the table shows the gap.
* The net-worth read can fail on its own. The months are still stored; only
  the net-worth column is missing, and the run says so.
* Nothing here prints a dollar figure. The run log goes to a file a scheduled
  job keeps; the figures are for `stonksmithdb cashflow` to show on request.
"""

import datetime as dt
from typing import Any, ClassVar

from stonksmith.etc.cashflow import (
    DEFAULT_MONTHS,
    MAX_MONTHS,
    Reading,
    build_months,
    monthly_income,
    monthly_spending,
    net_worth_readings,
    save,
    window,
)
from stonksmith.etc.connection import Connection
from stonksmith.etc.context import Context

#: The -o option that sets how many calendar months are read.
MONTHS_OPTION: str = "MONTHS"


def months_option(raw: Any) -> tuple[int, str | None]:
    """
    The MONTHS option, read and bounded.
    :param raw: What -o MONTHS= gave, or None
    :return: (months to read; why the value given was refused, or None)
    :rtype: tuple[int, str | None]
    """

    if raw is None or str(raw).strip() == "":
        return DEFAULT_MONTHS, None

    text: str = str(raw).strip()

    if not (text.isascii() and text.isdigit()) or not 1 <= int(text) <= MAX_MONTHS:
        return DEFAULT_MONTHS, (
            f"MONTHS={text!r} is not a whole number from 1 to {MAX_MONTHS}; "
            f"reading {DEFAULT_MONTHS}"
        )

    return int(text), None


class CashFlowModule:
    """Record Monarch's monthly cash flow and net worth."""

    name: str = "cashflow"
    description: str = "Read monthly income, spending and net worth from Monarch"
    supported_brokers: ClassVar[list[str]] = ["monarch"]

    def __init__(self) -> None:
        self.export_format: str = "print"
        self.months: int = DEFAULT_MONTHS
        self.refused: str | None = None

    def options(
        self, context: Context | None, module_options: dict[str, Any] | None = None
    ) -> None:
        """
        Set up module options.
        :param context: Execution context supplied by ModuleLoader
        :param module_options: MONTHS sets how many calendar months are read,
            counting the one in progress
        """

        del context

        options: dict[str, Any] = module_options or {}
        self.export_format = options.get("EXPORT", "print")
        self.months, self.refused = months_option(options.get(MONTHS_OPTION))

    def on_login(self, context: Context, connection: Connection) -> bool:
        """
        Read and store the cash flow.
        :return: False when nothing reached the database
        :rtype: bool
        """

        if self.refused:
            context.log.fail(msg=self.refused)

        # Any, because the methods below are the Monarch broker's own and the
        # check just after this is what stands behind calling them.
        broker: Any = connection
        needed = ("fetch_cash_flow", "fetch_net_worth")

        if not all(callable(getattr(broker, name, None)) for name in needed):
            context.log.fail(
                msg=f"This module needs the Monarch broker, not {connection.broker}."
            )
            return False

        engine: Any = getattr(context.db, "db_engine", None)

        if engine is None:
            context.log.fail(msg="DB contract violation: context.db has no engine.")
            return False

        today: dt.date = dt.datetime.now(tz=dt.UTC).date()
        start, end = (day.isoformat() for day in window(today, self.months))

        try:
            income = monthly_income(broker.fetch_cash_flow(start, end, "income"))
            spending = monthly_spending(
                broker.fetch_cash_flow(start, end, "expense", "category_group")
            )

        except Exception as e:
            context.log.fail(msg=f"Could not read cash flow from Monarch: {e}")
            return False

        months = build_months(income=income, spending=spending, today=today)

        if not months:
            context.log.fail(
                msg=f"Monarch reported no income or spending from {start} to "
                f"{end}. Nothing was written."
            )
            return False

        readings: list[Reading] = []

        try:
            readings = net_worth_readings(broker.fetch_net_worth(start, end))

        except Exception as e:
            # The months stand on their own; only the net-worth column is lost.
            context.log.fail(
                msg=f"Could not read net worth from Monarch: {e}. The months "
                "are still recorded."
            )

        stored: int = save(
            engine=engine,
            months=months,
            groups=spending,
            readings=readings,
            fetched_at=dt.datetime.now(tz=dt.UTC).strftime("%Y-%m-%d %H:%M:%S"),
        )
        full: int = sum(1 for month in months if month.complete)
        context.log.success(
            msg=f"Recorded {stored} month(s) of cash flow ({full} full) and "
            f"{len(readings)} net-worth reading(s). See them with "
            "`stonksmithdb cashflow`."
        )

        return True
