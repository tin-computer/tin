"""Rate everyone in People who did something and has no current rating.

`people.rate` runs the one ICP rater (`people_rating`, the same call RB2B and the LinkedIn reads
use) over the project's people who visited, reacted, commented, viewed a profile, connected with
a member since Tin first read their connections, starred a repository or were rated before, and
have no current rating. It's how a project's earlier visitors get rated when it starts using
the rater, how everyone moves to a new scale, and, with `again`, how everyone is re-rated after
the ICP file changes. Imported connections with
nothing but a `connected` event are never picked up on their own; a member who wants a list
rated (a second-degree pull for a campaign, say) names its People tag, and the run then rates
the people with that tag instead, whatever they did, and looks up no phone numbers. A member's
own rating is never replaced.

A run rates in rounds that each fit one activity, and keeps going until nobody is left, a round
gives nobody a rating (the model failing for everyone it tried) or the project's daily guard
holds it. The run lists whom it rated in people/ratings.md. Only counts pass through Temporal.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from tin_lite import people_icp, people_intent
from tin_lite.domain import PEOPLE_RATE_WORKFLOW_NAME

KEY = PEOPLE_RATE_WORKFLOW_NAME
WORKFLOW_ID = UUID("4c7e2a91-d35b-4f08-a6e2-8b1f9c03d7a5")
INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "project_id": {"type": "string", "format": "uuid"},
        "tag": {
            "type": "string",
            "title": "People tag (optional)",
            "minLength": 1,
            "maxLength": 60,
            "description": (
                "Leave empty to rate everyone who visited or engaged. Or name a People tag to "
                "rate the people with it instead, such as a list pulled for a campaign; that run "
                "looks up no phone numbers."
            ),
        },
        "again": {
            "type": "boolean",
            "title": "Your ICP file changed: rate everyone again",
            "default": False,
            "description": (
                "Also rates again everyone rated before the last change to strategy/ICP.md. "
                "Off, an edit to the file only counts for new ratings."
            ),
            "x-tin-ui": {"advanced": True},
        },
    },
    "required": ["project_id"],
}
PATH = "people/ratings.md"
PATHS = {"ratings.md": PATH}
LIMITS = {"ratings.md": 400_000}
# People listed in the file, best fit first; the rest are counted.
LISTED = 400
# Ratings these runs make per project per day: a runaway guard well above a backfill.
RATED_PER_DAY = 1500


def _cell(value: Any) -> str:
    return " ".join(str(value or "").split()).replace("|", "/")


def tag_of(inputs: dict | None) -> str | None:
    """The People tag a run rates, or None for everyone who did something."""

    from tin_lite.people_records import clean_tag

    tag = (inputs or {}).get("tag")
    return clean_tag(tag) if isinstance(tag, str) and tag.strip() else None


def again_of(inputs: dict | None) -> bool:
    """Whether a run also rates whoever was rated against other words of the ICP file."""

    return (inputs or {}).get("again") is True


# A rating a member set by hand on the 1 to 4 scale counted as a good fit from here.
OLD_GOOD = 3


def crossed(people: list[dict]) -> list[dict]:
    """Of people a member had rated by hand from 1 to 4, those whose new fit is on the other
    side of a good one."""

    return [
        person
        for person in people
        if person.get("fit") is not None
        and person.get("by_hand") is not None
        and (person["by_hand"] >= OLD_GOOD) != (person["fit"] >= people_icp.GOOD)
    ]


def report(
    people: list[dict],
    *,
    rated: int,
    left: int,
    tag: str | None = None,
    by_hand: list[dict] | None = None,
) -> str:
    """The run's ratings, best fit first, with each reason, after the people a member had
    rated by hand whose new fit says otherwise (`by_hand`, from `crossed`)."""

    lines = ["# People rated against your ICP", ""]
    if not people:
        lines.append("Nobody needed a rating this time.")
    else:
        who = f"tagged {tag}" if tag else "who visited your site or engaged on LinkedIn or GitHub"
        lines += [
            f"Tin rated {rated} {'person' if rated == 1 else 'people'} {who}. Fit goes from 0 to "
            f"{people_icp.FIT_MOST}: {people_icp.GOOD} is a good fit, {people_icp.STRONG} a strong "
            "one, and 0 is someone your ICP rules out. Intent goes from 0 to 99 and comes from "
            f"what they and their company did: a good fit with an intent of {people_intent.LEAD} "
            "or more is a lead.",
        ]
    if by_hand:
        lines += [
            "",
            "## Rated by hand before, and now on the other side of a good fit",
            "",
            "Someone on your team had rated these people from 1 to 4. Set the fit yourself on "
            "their page where Tin has it wrong; Tin never replaces it.",
            "",
            "| Name | Headline | Rated by hand | Fit now | Why |",
            "| --- | --- | --- | --- | --- |",
        ]
        lines += [
            f"| {_cell(person.get('name'))} | {_cell(person.get('headline'))} | "
            f"{person['by_hand']} of 4 | {people_icp.fit_text(person['fit'])} | "
            f"{_cell(person.get('reason'))} |"
            for person in by_hand[:LISTED]
        ]
    if people:
        lines += [
            "",
            "## Everyone rated",
            "",
            "| Name | Headline | Fit | Intent | Why |",
            "| --- | --- | --- | --- | --- |",
        ]
        for person in people[:LISTED]:
            label = people_icp.fit_text(person.get("fit")) or "—"
            lines.append(
                f"| {_cell(person.get('name'))} | {_cell(person.get('headline'))} | {label} | "
                f"{person.get('intent') or 0} | {_cell(person.get('reason'))} |"
            )
        if len(people) > LISTED:
            lines += ["", f"And {len(people) - LISTED} more, in Leads."]
    if left:
        lines += ["", f"{left} more still need a rating; starting it again continues with them."]
    return "\n".join(lines) + "\n"


def summary(
    *,
    rated: int,
    good: int,
    left: int,
    available: bool,
    has_icp: bool,
    held: str = "",
    phones: int = 0,
    tag: str | None = None,
    crossed: int = 0,
) -> str:
    if held == "running":
        return "Another rating run for this project is still going, so this one rated nobody."
    if held == "daily":
        return "Tin has rated as many people as it does in a day here; start it again tomorrow."
    if not available:
        return "Rating isn't available on this deployment, so nobody was rated."
    if not has_icp:
        return "Add strategy/ICP.md so Tin can rate people against it."
    found = (
        f" Found phone numbers for {phones} {'lead' if phones == 1 else 'leads'}." if phones else ""
    )
    if not rated:
        if tag:
            return f"Everyone tagged {tag} already has a current rating."
        return "Everyone who did something already has a current rating." + found
    said = f"Rated {rated} {'person' if rated == 1 else 'people'}"
    said += f", {good} a good or strong fit" if good else ", none a good or strong fit"
    if crossed:
        said += f"; {crossed} your team had rated otherwise by hand"
    return said + (f"; {left} still to rate." if left else ".") + found
