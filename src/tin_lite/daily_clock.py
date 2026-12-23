"""When a project's daily post goes (notifications_daily.py), and how long Tin's message after
an accepted connection request waits for it (campaigns.next_step).

Both read the same clock, the project's time zone, so the post that tells a sender who accepted
always comes a working day before Tin writes to that person.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

# Each weekday at this hour, in the project's time zone.
POST_AT = time(9, 0)
SATURDAY = 5


def zone(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(name or "UTC")
    except Exception:  # noqa: BLE001 - an unknown zone reads as UTC
        return ZoneInfo("UTC")


def _at(day: date, zone: ZoneInfo) -> datetime:
    return datetime.combine(day, POST_AT, tzinfo=zone)


def _weekday_before(day: date) -> date:
    day -= timedelta(days=1)
    while day.weekday() >= SATURDAY:
        day -= timedelta(days=1)
    return day


def _weekday_from(day: date) -> date:
    while day.weekday() >= SATURDAY:
        day += timedelta(days=1)
    return day


def window(now: datetime, zone: ZoneInfo) -> tuple[str, datetime, datetime] | None:
    """The local date and [start, end) of the daily post due now: from the weekday post before
    it to today's, so Monday's covers Friday morning to Monday morning. None on a weekend and
    before 9:00 local."""

    local = now.astimezone(zone)
    today = local.date()
    if today.weekday() >= SATURDAY or local.time() < POST_AT:
        return None
    return today.isoformat(), _at(_weekday_before(today), zone), _at(today, zone)


def reported_at(at: datetime, zone: ZoneInfo) -> datetime:
    """When the daily post that covers `at` goes: the first weekday 9:00 after it."""

    local = at.astimezone(zone)
    day = local.date()
    if local.time() >= POST_AT:
        day += timedelta(days=1)
    return _at(_weekday_from(day), zone)


def hold_until(at: datetime, zone: ZoneInfo) -> datetime:
    """How long Tin's own message to someone who accepted at `at` waits: one working day after
    the daily post that names them, so the sender can write first."""

    told = reported_at(at, zone).date()
    return _at(_weekday_from(told + timedelta(days=1)), zone)


def label(start: datetime, end: datetime) -> str:
    """The days a window covers, as the post's heading reads: 'Mon Dec 21', or 'Fri Dec 18 to
    Sun Dec 20' when it spans a weekend."""

    first, last = start.date(), end.date() - timedelta(days=1)

    def written(day: date) -> str:
        return f"{day:%a %b} {day.day}"

    return written(first) if first >= last else f"{written(first)} to {written(last)}"
