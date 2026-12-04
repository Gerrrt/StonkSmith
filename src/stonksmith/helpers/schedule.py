# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""
schedule.py: The dates a recurring contribution posted on.

Pure -- dates in, dates out. Two brokers estimate what was paid in since a unit
count was last true, and both need the same answer to "which contributions are
not in that count yet": TSP for a uniformed member's monthly allotment, and
manual accounts for a recurring deposit the operator states. One function, so
the two cannot disagree about whether a contribution on the anchoring day is
already counted.
"""

import calendar
import datetime as dt


def posting_dates(start: dt.date, end: dt.date, day: int | None) -> list[dt.date]:
    """
    Every date a contribution posted over a window.

    One per month, strictly after ``start`` and on or before ``end``. Strictly
    after, because ``start`` is the date the unit count was already true: a
    contribution that posted that day is in the count, and counting it again is
    the one error this whole path exists to avoid.

    A day past the end of a short month is clamped to that month's last day, so
    a member paid on the 31st still accrues in February rather than skipping it.
    :param start: The date the anchoring unit count was true
    :param end: The run date
    :param day: Day of the month a contribution posts; None means the last day of each
        month
    :return: The posting dates, in order
    """

    dates: list[dt.date] = []
    year, month = start.year, start.month

    while (year, month) <= (end.year, end.month):
        last: int = calendar.monthrange(year, month)[1]
        when = dt.date(year, month, min(day or last, last))

        if start < when <= end:
            dates.append(when)

        year, month = (year + 1, 1) if month == 12 else (year, month + 1)

    return dates
