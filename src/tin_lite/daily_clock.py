"""When a project's daily post goes (notifications_daily.py), and how long Tin's message after
an accepted connection request waits for it (campaigns.next_step).

Both read the same clock, the project's time zone, so the post that tells a sender who accepted
always comes before Tin writes to that person.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

# Every day at this hour, in the project's time zone.
POST_AT = time(9, 0)
SATURDAY = 5


def zone(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(name or "UTC")
    except Exception:  # noqa: BLE001 - an unknown zone reads as UTC
        return ZoneInfo("UTC")


def _at(day: date, zone: ZoneInfo) -> datetime:
    return datetime.combine(day, POST_AT, tzinfo=zone)


def window(now: datetime, zone: ZoneInfo) -> tuple[str, datetime, datetime] | None:
    """The local date and [start, end) of the daily post due now: yesterday's 9:00 to today's.
    None before 9:00 local."""

    local = now.astimezone(zone)
    today = local.date()
    if local.time() < POST_AT:
        return None
    return today.isoformat(), *covers(today, zone)


def covers(day: date, zone: ZoneInfo) -> tuple[datetime, datetime]:
    """[start, end) of the post that goes on `day`."""

    return _at(day - timedelta(days=1), zone), _at(day, zone)


def reported_at(at: datetime, zone: ZoneInfo) -> datetime:
    """When the daily post that covers `at` goes: the first 9:00 after it."""

    local = at.astimezone(zone)
    return _at(local.date() + timedelta(days=local.time() >= POST_AT), zone)


def hold_until(at: datetime, zone: ZoneInfo) -> datetime:
    """How long Tin's own message to someone who accepted at `at` waits: until the first weekday
    after the daily post that names them, so the sender can write first. From the start of that
    day, not 9:00: a campaign that runs earlier in the morning would lose another day."""

    day = reported_at(at, zone).date() + timedelta(days=1)
    while day.weekday() >= SATURDAY:
        day += timedelta(days=1)
    return datetime.combine(day, time(0), tzinfo=zone)


def label(start: datetime) -> str:
    """The day a post covers, as its heading reads: 'Mon Dec 21'."""

    return f"{start:%a %b} {start.day}"
