"""Whether a person is a prospect or a lead yet, from what they did and how well they fit.

One rule, for the new lead post (main_channel_leads.py) and the weekly update's prospects and
leads (weekly_update_pack.py), so the two never disagree:

- Lead: a person who replied, asked a question or booked a call, whatever their fit; or a
  person who fits (`icp_fit` of 3 or 4) and has given two different signals.
- Prospect: a person who fits and has given one signal so far.

A signal is something the person did (SIGNALS), read from their `record_events`: visited the
site, viewed a profile, connected, reacted to or commented on a post, starred the repository.
Doing the same thing again is not a second signal, and an accepted request and the connection
it made are one. A visit only their company was identified for (COMPANY_VISIT) counts as the
visit once the person did something themselves; alone it says nothing about them. What the team
did (`invited`, `messaged`) and a connection from before Tin looked (`connected`) don't count.

Two events answer directly: a reply, and a visit whose report says they asked for something
(`Event.answered`). A booked call counts as soon as it is recorded as an event: add its kind to
ANSWERS.

Pure: no I/O. Callers pass each person's events from the start, not only this week's, since
the second signal may come months after the first.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import NamedTuple

LEAD = "lead"
PROSPECT = "prospect"
# weekly_update_pack.WARM_FIT and up is a fit: "Good fit" (3) or "Strong fit" (4).
FIT = 3
# People who did one of these are leads at once, rated or not.
ANSWERS = frozenset({"replied"})
# Event kind to the signal it is.
SIGNALS = {
    "visited": "visit",
    "viewed": "profile view",
    "accepted": "connection",
    "new_connection": "connection",
    "reacted": "post",
    "commented": "post",
    "starred": "star",
}
KINDS = (*SIGNALS, *sorted(ANSWERS))
# A visit's `detail.source` when only the person's company was identified
# (people_records.COMPANY_VISIT).
COMPANY_VISIT = "rb2b_company"


class Event(NamedTuple):
    """`source` and `tier` are the event's own `detail`."""

    kind: str
    at: datetime
    source: str | None = None
    tier: str | None = None

    @property
    def answered(self) -> bool:
        """They wrote back, or a visitor report says they asked for something on the site.
        Visits RB2B or PostHog showed also carry the tier `lead`, and mean only a visit."""

        return self.kind in ANSWERS or (
            self.kind == "visited" and self.tier == "lead" and not self.source
        )


class Reached(NamedTuple):
    """When the person became a prospect and when a lead; None for a stage not reached."""

    prospect: datetime | None
    lead: datetime | None

    @property
    def stage(self) -> str | None:
        return LEAD if self.lead else PROSPECT if self.prospect else None


def reached(events: Iterable[Event], fit: float | None) -> Reached:
    """When a person reached each stage, by the rule above. `events` is everything they did so
    far, in any order; `fit` their `icp_fit`, None when not rated."""

    fits = fit is not None and fit >= FIT
    prospect = lead = None
    signals: set[str] = set()
    themselves = False
    for event in sorted(events, key=lambda e: e.at):
        if event.answered:
            lead = lead or event.at
            continue
        signal = SIGNALS.get(event.kind)
        if not fits or signal is None:
            continue
        signals.add(signal)
        themselves = themselves or event.source != COMPANY_VISIT
        if lead or not themselves:
            continue
        if len(signals) > 1:
            lead = event.at
        else:
            prospect = prospect or event.at
    return Reached(prospect, lead)
