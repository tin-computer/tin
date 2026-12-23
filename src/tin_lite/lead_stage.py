"""Whether a person is a prospect or a lead yet, from what they did and how well they fit.

One rule, used wherever Tin counts or announces prospects and leads:

- Lead: a person who replied, asked a question or booked a call, whatever their fit; or a
  person who fits (`icp_fit` of 3 or 4) and has given two or more signals.
- Prospect: a person who fits and has given one signal so far.

A signal is something the person did themselves (SIGNALS), read from their `record_events`:
visited the site, viewed a profile, accepted a connection request or connected, reacted,
commented, starred the repository. What the team did (`invited`, `messaged`), a connection
that was there before Tin looked (`connected`) and a visit only their company was identified
for (COMPANY_VISIT) are not theirs, so they don't count.

One act can be recorded twice, so:
- an accepted request and the new connection it made are one signal, once per person;
- the same kind of signal twice on one day is one signal. On another day it counts again.

Today a reply is the only direct answer Tin records on a person (`replied`). A question or a
booked call counts as soon as it is recorded as an event: add its kind to ANSWERS.

Pure: no I/O. Callers pass each person's events from the start, not only this week's, since
the second signal may come months after the first.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime, tzinfo
from typing import NamedTuple

LEAD = "lead"
PROSPECT = "prospect"
# weekly_update_pack.WARM_FIT and up is a fit: "Good fit" (3) or "Strong fit" (4).
FIT = 3
# People who did one of these are leads at once, rated or not.
ANSWERS = frozenset({"replied"})
_CONNECTION = "connection"
# Event kind to the signal it is.
SIGNALS = {
    "visited": "visit",
    "viewed": "profile view",
    "accepted": _CONNECTION,
    "new_connection": _CONNECTION,
    "reacted": "reaction",
    "commented": "comment",
    "starred": "star",
}
KINDS = (*SIGNALS, *sorted(ANSWERS))
# A visit's `detail.source` when only the person's company was identified
# (people_records.COMPANY_VISIT).
COMPANY_VISIT = "rb2b_company"


class Event(NamedTuple):
    kind: str
    at: datetime
    source: str | None = None


class Reached(NamedTuple):
    """When the person became a prospect and when a lead; None for a stage not reached."""

    prospect: datetime | None
    lead: datetime | None

    @property
    def stage(self) -> str | None:
        return LEAD if self.lead else PROSPECT if self.prospect else None


def reached(events: Iterable[Event], fit: float | None, *, tz: tzinfo = UTC) -> Reached:
    """When a person reached each stage, by the rule above. `events` is everything they did so
    far, in any order; `fit` their `icp_fit`, None when not rated; `tz` the project's time
    zone, for what counts as one day."""
    fits = fit is not None and fit >= FIT
    prospect = lead = None
    seen: set[tuple] = set()
    for event in sorted(events, key=lambda e: e.at):
        if event.kind in ANSWERS:
            lead = lead or event.at
            continue
        signal = SIGNALS.get(event.kind)
        if not fits or signal is None or event.source == COMPANY_VISIT:
            continue
        key = (signal,) if signal == _CONNECTION else (signal, event.at.astimezone(tz).date())
        if key in seen:
            continue
        seen.add(key)
        if len(seen) == 1:
            # Someone who had replied already is past this stage.
            prospect = None if lead else event.at
        elif len(seen) == 2:
            lead = lead or event.at
    return Reached(prospect, lead)
