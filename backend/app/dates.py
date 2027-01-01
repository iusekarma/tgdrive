"""Which of the dates in a file's details can be true.

Files carry dates that can't be: a camera or an app that wrote junk (the year
4501), or a zero, read as the start of its clock. They stay in the stored
details, as they were read, and are left out whenever details are used: the
file then goes by when it was added.
"""
from __future__ import annotations

import calendar
from datetime import datetime

DAY = 86_400
#: How far past being added a date may be: a time taken has no time zone, and
#: clocks differ.
SLACK = DAY
#: No photo's date is before this (1900).
EARLIEST = -2_208_988_800
#: The days clocks count from, which a zero is read as: 1904 (MP4) and 1970.
ZERO_DAYS = {-2_082_844_800 // DAY, 0}


def taken_seconds(text) -> int | None:
    """Unix seconds of a `taken`, its camera-local time as if UTC; None if it isn't a time."""
    try:
        return calendar.timegm(datetime.strptime(text, "%Y-%m-%d %H:%M:%S").timetuple())
    except (TypeError, ValueError):
        return None


def possible(at: int, added: int) -> bool:
    """Whether a file added at `added` can be from `at`: not from after it was added."""
    return EARLIEST <= at <= added + SLACK and at // DAY not in ZERO_DAYS


def believable(info: dict, added: int) -> dict:
    """`info` without the dates that can't be true. A false `taken` takes
    `modified` with it, so the file goes by when it was added, and leaves
    `dated`: reading the file again would only find the same."""
    taken, modified = taken_seconds(info.get("taken")), info.get("modified")
    if taken is not None and not possible(taken, added):
        return {**{k: v for k, v in info.items() if k not in ("taken", "modified")}, "dated": 1}
    if isinstance(modified, int) and not possible(modified, added):
        return {k: v for k, v in info.items() if k != "modified"}
    return info
