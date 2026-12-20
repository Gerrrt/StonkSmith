# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""A savings rate is income less spending over whole months Monarch reported.

Three ways the cash-flow view could print a confident, wrong rate, each pinned
below:

* the month in progress averaged in -- by the 20th, two-thirds of a month's
  spending beside a whole paycheck reads as a savings rate nobody has;
* a month, an amount or a field Monarch did not give read as 0, which turns
  "unknown" into "nothing was spent";
* a category group re-categorised away keeping its old figure on the next
  read, so its spending is counted under both names.

And one about where the figures go: the reader opens the database read-only,
so `stonksmithdb cashflow` cannot create the Monarch database it reports on.

The payload shapes are the ones Monarch's GetCashFlow and GetNetWorthHistory
returned on 2026-12-20, with invented figures.
"""

import datetime as dt
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine

from stonksmith.brokers.monarch.broker import MonarchBroker
from stonksmith.etc.cashflow import (
    DATABASE_NAME,
    CashFlow,
    Month,
    build_months,
    load,
    monthly_income,
    monthly_spending,
    net_worth_readings,
    report,
    save,
    top_groups,
    trailing,
    window,
)
from stonksmith.modules.cashflow_module import CashFlowModule, months_option

TODAY = dt.date(2026, 12, 20)


def income_payload(*months: tuple[str, Any]) -> dict[str, Any]:
    return {"data": [{"month": month, "amount": amount} for month, amount in months]}


def spending_payload(*rows: tuple[str, str, Any]) -> dict[str, Any]:
    return {
        "data": [
            {
                "entity_name": name,
                "entity_type": "category_group",
                "month": month,
                "amount": amount,
            }
            for month, name, amount in rows
        ]
    }


WORTH: dict[str, Any] = {
    "snapshots": [
        {
            "date": "2026-10-01",
            "net_worth": 100000.0,
            "assets_balance": 300000.0,
            "liabilities_balance": -200000.0,
        },
        {"date": "2026-11-01", "net_worth": 102000.0},
        {"date": "2026-11-30", "net_worth": 103000.0},
    ]
}


def engine_at(directory: Path) -> Engine:
    return create_engine(f"sqlite:///{directory / DATABASE_NAME}")


class WindowTests(unittest.TestCase):
    def test_thirteen_months_reach_back_to_the_same_month_last_year(self) -> None:
        self.assertEqual(window(TODAY, 13), (dt.date(2025, 12, 1), TODAY))

    def test_one_month_is_this_month_alone(self) -> None:
        self.assertEqual(window(dt.date(2026, 1, 5), 1)[0], dt.date(2026, 1, 1))

    def test_the_months_option_is_bounded_and_says_so(self) -> None:
        self.assertEqual(months_option(None), (13, None))
        self.assertEqual(months_option("24"), (24, None))

        for bad in ("0", "121", "-3", "1e2", "twelve", "²"):
            months, why = months_option(bad)
            self.assertEqual(months, 13, bad)
            self.assertIsNotNone(why, bad)


class ParsingTests(unittest.TestCase):
    def test_spending_is_stored_positive_and_split_by_group(self) -> None:
        found = monthly_spending(
            spending_payload(
                ("2026-11-01", "Fixed Costs", -2000.0),
                ("2026-11-01", "Guilt-Free", "-$500.00"),
            )
        )

        self.assertEqual(
            found,
            {
                ("2026-11-01", "Fixed Costs"): 2000.0,
                ("2026-11-01", "Guilt-Free"): 500.0,
            },
        )

    def test_an_unreadable_entry_is_dropped_not_read_as_zero(self) -> None:
        found = monthly_income(
            income_payload(
                ("2026-11-01", 5000.0),
                ("2026-10-01", None),
                ("2026-10-01", float("nan")),
                ("not a date", 10.0),
                ("2026-09-01", True),
            )
        )

        self.assertEqual(found, {"2026-11-01": 5000.0})

    def test_any_answer_shape_gives_rows_or_nothing(self) -> None:
        for payload in (None, 7, "x", [], {"data": 3}, {"data": [1, "a", None]}):
            self.assertEqual(monthly_income(payload), {})
            self.assertEqual(monthly_spending(payload), {})
            self.assertEqual(net_worth_readings(payload), [])

    def test_a_group_name_is_one_short_line(self) -> None:
        ((_, name),) = monthly_spending(
            spending_payload(("2026-11-01", "a\nb" + "x" * 500, -1.0))
        )

        self.assertNotIn("\n", name)
        self.assertLessEqual(len(name), 80)

    def test_net_worth_readings_come_back_oldest_first(self) -> None:
        readings = net_worth_readings(WORTH)

        self.assertEqual(
            [r.day for r in readings], ["2026-10-01", "2026-11-01", "2026-11-30"]
        )
        self.assertEqual(readings[0].liabilities, -200000.0)
        self.assertIsNone(readings[1].assets)


class MonthTests(unittest.TestCase):
    def test_the_month_in_progress_is_kept_but_marked_incomplete(self) -> None:
        months = build_months(
            income={"2026-11-01": 5000.0, "2026-12-01": 5000.0},
            spending={("2026-11-01", "A"): 4000.0, ("2026-12-01", "A"): 100.0},
            today=TODAY,
        )

        self.assertEqual(
            [(m.month, m.complete) for m in months],
            [("2026-11-01", True), ("2026-12-01", False)],
        )

    def test_spending_with_no_income_is_a_month_of_no_income(self) -> None:
        (month,) = build_months(
            income={}, spending={("2026-10-01", "A"): 300.0}, today=TODAY
        )

        self.assertEqual((month.income, month.spending), (0.0, 300.0))
        self.assertIsNone(month.rate)

    def test_the_average_leaves_out_the_month_in_progress(self) -> None:
        cashflow = CashFlow(
            months=(
                Month("2026-10-01", 5000.0, 4000.0, True),
                Month("2026-11-01", 5000.0, 3000.0, True),
                # Nearly all income and no spending yet: the month that would
                # make the rate look best is the one that is not over.
                Month("2026-12-01", 5000.0, 100.0, False),
            )
        )

        summary = trailing(cashflow)

        assert summary is not None
        self.assertEqual(summary.months, 2)
        self.assertEqual(summary.saved, 3000.0)
        self.assertEqual(summary.monthly_saved, 1500.0)
        self.assertAlmostEqual(summary.rate or 0, 0.3)
        self.assertEqual(summary.yearly_spending, 42000.0)

    def test_the_average_is_the_newest_twelve_full_months(self) -> None:
        months = tuple(
            Month(f"{2025 + (i // 12)}-{i % 12 + 1:02d}-01", 1000.0, float(i), True)
            for i in range(14)
        )

        summary = trailing(CashFlow(months=months))

        assert summary is not None
        self.assertEqual((summary.first, summary.last), ("2025-03-01", "2026-02-01"))

    def test_no_full_month_means_no_average(self) -> None:
        only = CashFlow(months=(Month("2026-12-01", 1.0, 1.0, False),))

        self.assertIsNone(trailing(only))
        lines, failed = report(only)
        self.assertFalse(failed)
        self.assertIn("No full month yet", "\n".join(lines))


class StorageTests(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.directory = Path(self._dir.name)
        self.engine = engine_at(self.directory)

    def tearDown(self) -> None:
        self.engine.dispose()
        self._dir.cleanup()

    def store(self, groups: dict[tuple[str, str], float]) -> None:
        save(
            engine=self.engine,
            months=build_months(
                income={"2026-11-01": 5000.0}, spending=groups, today=TODAY
            ),
            groups=groups,
            readings=net_worth_readings(WORTH),
            fetched_at="2026-12-20 03:00:00",
        )

    def test_a_read_comes_back_as_it_went_in(self) -> None:
        self.store({("2026-11-01", "Fixed Costs"): 3000.0})

        cashflow = load(self.directory)

        assert cashflow is not None
        self.assertEqual(cashflow.months, (Month("2026-11-01", 5000.0, 3000.0, True),))
        self.assertEqual(cashflow.groups, {("2026-11-01", "Fixed Costs"): 3000.0})
        self.assertEqual(len(cashflow.readings), 3)
        self.assertEqual(cashflow.fetched_at, "2026-12-20 03:00:00")

    def test_a_group_recategorised_away_does_not_keep_its_old_figure(self) -> None:
        self.store({("2026-11-01", "Shopping"): 800.0, ("2026-11-01", "Gifts"): 200.0})
        self.store({("2026-11-01", "Gifts"): 1000.0})

        cashflow = load(self.directory)

        assert cashflow is not None
        self.assertEqual(cashflow.groups, {("2026-11-01", "Gifts"): 1000.0})
        self.assertEqual(cashflow.months[0].spending, 1000.0)

    def test_the_reader_cannot_create_the_database(self) -> None:
        with tempfile.TemporaryDirectory() as empty:
            self.assertIsNone(load(Path(empty)))
            self.assertEqual(list(Path(empty).iterdir()), [])

    def test_a_monarch_database_that_never_read_cash_flow_is_nothing_yet(self) -> None:
        with tempfile.TemporaryDirectory() as other:
            engine = engine_at(Path(other))
            with engine.begin() as conn:
                conn.exec_driver_sql("CREATE TABLE accounts (id INTEGER)")
            engine.dispose()

            self.assertIsNone(load(Path(other)))
            lines, failed = report(load(Path(other)))
            self.assertTrue(failed)
            self.assertIn("-M cashflow", lines[0])


class ReportTests(unittest.TestCase):
    def test_the_report_names_the_rate_the_groups_and_the_net_worth(self) -> None:
        cashflow = CashFlow(
            months=(
                Month("2026-10-01", 5000.0, 4000.0, True),
                Month("2026-11-01", 5000.0, 3000.0, True),
                Month("2026-12-01", 2500.0, 500.0, False),
            ),
            groups={
                ("2026-10-01", "Fixed Costs"): 3000.0,
                ("2026-10-01", "Guilt-Free"): 1000.0,
                ("2026-11-01", "Fixed Costs"): 3000.0,
                # In progress: not in the shares.
                ("2026-12-01", "Travel"): 500.0,
            },
            readings=tuple(net_worth_readings(WORTH)),
            fetched_at="2026-12-20 03:00:00",
        )

        lines, failed = report(cashflow)
        text = "\n".join(lines)

        self.assertFalse(failed)
        self.assertIn("2026-12*", text)
        self.assertIn("saved $3,000 (30% of income), $1,500 a month", text)
        self.assertIn("Where it went: Fixed Costs 86%, Guilt-Free 14%", text)
        self.assertNotIn("Travel", text)
        self.assertIn("$100,000 on 2026-10-01 to $103,000 on 2026-11-30", text)
        # November's column is the latest reading dated in November.
        self.assertRegex(text, r"2026-11 .*\$103,000")

    def test_a_negative_month_prints_as_negative(self) -> None:
        lines, _ = report(CashFlow(months=(Month("2026-11-01", 1000.0, 1500.0, True),)))

        self.assertIn("-$500", "\n".join(lines))

    def test_top_groups_never_ranks_a_refund_as_spending(self) -> None:
        cashflow = CashFlow(
            months=(Month("2026-11-01", 1.0, 1.0, True),),
            groups={("2026-11-01", "Refunds"): -50.0, ("2026-11-01", "Food"): 51.0},
        )
        summary = trailing(cashflow)

        assert summary is not None
        self.assertEqual(top_groups(cashflow, summary), [("Food", 51.0)])


class _Log:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def _record(self, msg: Any) -> None:
        self.messages.append(str(msg))

    fail = success = highlight = display = _record


class _Broker:
    broker = "Monarch"

    def __init__(self, worth_fails: bool = False) -> None:
        self.worth_fails = worth_fails
        self.asked: list[tuple[Any, ...]] = []

    def fetch_cash_flow(
        self, start: str, end: str, category_type: str, group_by_entity: str = ""
    ) -> dict[str, Any]:
        self.asked.append((start, end, category_type, group_by_entity))
        month = dt.datetime.now(tz=dt.UTC).date().replace(day=1).isoformat()
        if category_type == "income":
            return income_payload(("2026-01-01", 5000.0), (month, 2500.0))
        return spending_payload(("2026-01-01", "Fixed Costs", -4000.0))

    def fetch_net_worth(self, start: str, end: str) -> dict[str, Any]:
        if self.worth_fails:
            raise RuntimeError("boom")
        return WORTH


class ModuleTests(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.directory = Path(self._dir.name)
        self.engine = engine_at(self.directory)
        self.context: Any = Namespace(
            db=Namespace(db_engine=self.engine), log=_Log(), args=Namespace()
        )

    def tearDown(self) -> None:
        self.engine.dispose()
        self._dir.cleanup()

    def run_module(self, broker: Any, **options: Any) -> bool:
        module = CashFlowModule()
        module.options(context=None, module_options=options)
        return module.on_login(context=self.context, connection=broker)

    def test_a_read_is_stored_and_prints_no_dollar_figure(self) -> None:
        broker = _Broker()

        self.assertTrue(self.run_module(broker, MONTHS="3"))

        self.assertEqual(
            [a[2:] for a in broker.asked],
            [
                ("income", ""),
                ("expense", "category_group"),
            ],
        )
        cashflow = load(self.directory)
        assert cashflow is not None
        self.assertEqual(cashflow.months[0], Month("2026-01-01", 5000.0, 4000.0, True))
        self.assertFalse(cashflow.months[-1].complete)
        self.assertFalse(any("$" in m for m in self.context.log.messages))

    def test_a_failed_net_worth_read_still_stores_the_months(self) -> None:
        self.assertTrue(self.run_module(_Broker(worth_fails=True)))

        cashflow = load(self.directory)
        assert cashflow is not None
        self.assertEqual(cashflow.readings, ())
        self.assertIn("still recorded", "\n".join(self.context.log.messages))

    def test_another_broker_is_refused(self) -> None:
        self.assertFalse(self.run_module(Namespace(broker="TSP")))
        self.assertIsNone(load(self.directory))

    def test_an_empty_answer_writes_nothing(self) -> None:
        class Empty(_Broker):
            def fetch_cash_flow(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
                return {"data": []}

        self.assertFalse(self.run_module(Empty()))
        self.assertIsNone(load(self.directory))


class _Client:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        self.calls.append((name, arguments))
        return {}


class BrokerTests(unittest.TestCase):
    def test_the_reads_are_monthly_posted_only_and_name_a_generic_intent(self) -> None:
        broker = MonarchBroker.__new__(MonarchBroker)
        client = _Client()
        broker.client = client  # type: ignore[assignment]

        broker.fetch_cash_flow("2026-01-01", "2026-12-20", "expense", "category_group")
        broker.fetch_net_worth("2026-01-01", "2026-12-20")

        (flow_name, flow), (worth_name, worth) = client.calls
        self.assertEqual((flow_name, worth_name), ("GetCashFlow", "GetNetWorthHistory"))
        self.assertTrue(flow["exclude_pending"])
        self.assertEqual(flow["filters"], '{"category_type": "expense"}')
        self.assertIn('"group_by_time": "month"', flow["base_query"])
        self.assertEqual(flow["intent"], "cash_flow_planning")
        self.assertEqual(worth["interval"], "month")
        self.assertEqual(worth["intent"], "net_worth_tracking")


if __name__ == "__main__":
    unittest.main()
