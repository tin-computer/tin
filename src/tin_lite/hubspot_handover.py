"""Hand Tin's leads over to a client's HubSpot: `people.hubspot_handover`.

Each open lead (a good fit who showed interest) becomes a contact with an owner, one note (why
they fit, what they did, what was written on LinkedIn) and one task saying the next step, for
the salesperson `crm/handover.yaml` names. Then the lead is marked handed over in Tin.

A lead whose contact is already in HubSpot, by LinkedIn profile or email, gets the note and the
task on that contact, which itself is never changed. A contact with the same name and no
LinkedIn profile may be the same person or not: Tin writes nothing, and lists the lead for a
person to look at. The note and task carry the lead's Tin link, so a run that stopped halfway
adds only what is missing.

Runs preview by default: everything is matched and reported, nothing is written.
"""

from __future__ import annotations

import html
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import unquote
from uuid import UUID

import yaml

from tin_lite import crm_handover
from tin_lite.crm_sync import profile_url
from tin_lite.domain import HUBSPOT_HANDOVER_WORKFLOW_NAME
from tin_lite.hubspot_connection import HubSpotWriteRefused
from tin_lite.workflow_inputs import WorkflowInputError

KEY = HUBSPOT_HANDOVER_WORKFLOW_NAME
WORKFLOW_ID = UUID("1a009f51-5041-4ecb-a189-57a208c2511b")
PREVIEW, SEND = "preview", "send"
INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "project_id": {"type": "string", "format": "uuid"},
        "mode": {
            "type": "string",
            "title": "What to do",
            "description": "Preview says what would be added; send adds it to HubSpot.",
            "enum": [PREVIEW, SEND],
            "default": PREVIEW,
        },
    },
    "required": ["project_id"],
}
PATH = "crm/handover.yaml"
REPORT = "crm/handover.md"
LINKEDIN_PROPERTY = "hs_linkedin_url"
PROPERTY = re.compile(r"^[a-z][a-z0-9_]{0,99}$")
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
# Room for the report's rows, inside what crm_report publishes. What needs a person comes first.
ROWS_BYTES = 48_000
FIRST = ("unsure", "refused", "new", "existing")
# The owner has a day to act before the task is due.
DUE = timedelta(days=1)


@dataclass(frozen=True)
class Rules:
    default_owner: str
    # Whose LinkedIn the lead came through (the account's name in Integrations) -> owner email.
    by_linkedin: dict[str, str]
    linkedin_property: str = LINKEDIN_PROPERTY
    # Leads a person checked: not the HubSpot contact who shares their name.
    different_people: frozenset[str] = frozenset()


def _email(value: Any, where: str) -> str:
    if not isinstance(value, str) or not EMAIL.match(value.strip()):
        raise WorkflowInputError(f"{PATH}: {where} needs a HubSpot user's email")
    return value.strip().lower()


def load_rules(text: str) -> Rules:
    """Parse crm/handover.yaml. A problem in it is the founder's input: WorkflowInputError."""

    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError:
        raise WorkflowInputError(f"{PATH} isn't valid YAML") from None
    if not isinstance(data, dict) or data.get("crm") != "hubspot":
        raise WorkflowInputError(f"{PATH} should start with `crm: hubspot`")
    owners = data.get("owners")
    if not isinstance(owners, dict):
        raise WorkflowInputError(f"{PATH} needs `owners` with a `default`")
    linkedin = owners.get("linkedin") or {}
    if not isinstance(linkedin, dict):
        raise WorkflowInputError(f"{PATH}: `owners.linkedin` maps LinkedIn names to emails")
    prop = data.get("linkedin_property") or LINKEDIN_PROPERTY
    if not isinstance(prop, str) or not PROPERTY.match(prop):
        raise WorkflowInputError(f"{PATH}: `linkedin_property` isn't a HubSpot property name")
    different = data.get("different_people") or []
    if not isinstance(different, list):
        raise WorkflowInputError(f"{PATH}: `different_people` lists lead ids")
    return Rules(
        default_owner=_email(owners.get("default"), "`owners.default`"),
        by_linkedin={
            _flat(name).casefold(): _email(email, f"`owners.linkedin.{name}`")
            for name, email in linkedin.items()
        },
        linkedin_property=prop,
        different_people=frozenset(str(item).lower() for item in different),
    )


def _flat(value: Any) -> str:
    return " ".join(str(value or "").split())


def owner_of(lead: dict[str, Any], rules: Rules, accounts: dict[str, str]) -> str:
    """The owner's email. Whose LinkedIn the lead came through decides: the campaign's sender,
    else the teammate whose post or profile they last engaged with, else the one teammate
    connected to them. Everyone else, website visitors included, goes to the default owner.
    `accounts` maps members to their LinkedIn account's name. The rules may name the member
    instead: Tin doesn't always know what a LinkedIn account is called."""

    connected = lead.get("connected") or []
    member = (
        lead.get("sender")
        or (lead.get("last") or {}).get("member")
        or (connected[0] if len(connected) == 1 else None)
    )
    keys = (_flat(member).casefold(), _flat(accounts.get(member or "")).casefold())
    return next(
        (rules.by_linkedin[key] for key in keys if key in rules.by_linkedin), rules.default_owner
    )


def check_accounts(rules: Rules, accounts: dict[str, str]) -> None:
    """A LinkedIn in the rules that is nobody's here would quietly send its leads to the default
    owner, so the run stops before it writes. An id still holds when that LinkedIn is
    disconnected, so only names are checked."""

    known = {_flat(name).casefold() for name in accounts.values()}
    names = {key for key in rules.by_linkedin if not key.startswith("user_")}
    if unknown := sorted(names - known):
        raise WorkflowInputError(
            f"{PATH}: no LinkedIn connected in this project is called {', '.join(unknown)[:200]}. "
            "Use the name Integrations shows, or the account's id from list_integrations"
        )


def next_step(lead: dict[str, Any], thread: list[dict[str, Any]]) -> str:
    """The task's title, from where the LinkedIn conversation stands."""

    name = _flat(lead.get("name")) or "this lead"
    if thread and thread[-1].get("direction") == "inbound":
        return f"Reply to {name} on LinkedIn"
    if thread:
        return f"Follow up with {name}: no reply on LinkedIn yet"
    return f"Reach out to {name}"


def _names(name: str) -> tuple[str, str]:
    first, _, last = _flat(name).partition(" ")
    return first, last


def _same_name(lead: dict[str, Any], row: dict[str, Any]) -> bool:
    """First and last word equal, so a middle name or its split between fields doesn't hide a
    match."""

    ours = _flat(lead.get("name")).casefold().split()
    theirs = _flat(f"{row.get('firstname') or ''} {row.get('lastname') or ''}").casefold().split()
    return len(ours) > 1 and len(theirs) > 1 and (ours[0], ours[-1]) == (theirs[0], theirs[-1])


def _slug(url: Any) -> str | None:
    link = profile_url(str(url or ""))
    return unquote(link.rsplit("/", 1)[-1]).casefold() if link else None


@dataclass(frozen=True)
class Match:
    contact: str | None = None
    # A person has to look before Tin writes: `maybe` are the contacts it may be, when known.
    unsure: bool = False
    maybe: tuple[str, ...] = ()


async def match(client: Any, lead: dict[str, Any], rules: Rules) -> Match:
    """The lead's contact in HubSpot, none, or the ones a person has to look at."""

    prop = rules.linkedin_property
    slug = _slug(lead.get("profile_url"))
    email = _flat(lead.get("email")).lower()
    words = _flat(lead.get("name")).split()

    def has(name: str, operator: str, value: str) -> dict[str, str]:
        return {"propertyName": name, "operator": operator, "value": value}

    groups = []
    if slug:
        raw = profile_url(lead["profile_url"]).rsplit("/", 1)[-1]
        groups += [[has(prop, "CONTAINS_TOKEN", f"*{item}*")] for item in {slug, raw}]
    if email:
        groups.append([has("email", "EQ", email)])
    if len(words) > 1:
        groups.append(
            [
                has("firstname", "CONTAINS_TOKEN", words[0]),
                has("lastname", "CONTAINS_TOKEN", words[-1]),
            ]
        )
    if not groups:
        return Match()
    rows, complete = await client.search_contacts(groups, ["firstname", "lastname", "email", prop])
    exact, namesakes = [], []
    for row in rows:
        values = row.get("properties") or {}
        theirs = _slug(values.get(prop))
        if (slug and theirs == slug) or (email and _flat(values.get("email")).lower() == email):
            exact.append(str(row["id"]))
        elif theirs is None and _same_name(lead, values):
            namesakes.append(str(row["id"]))
    if len(exact) == 1:
        return Match(contact=exact[0])
    if exact:
        return Match(unsure=True, maybe=tuple(exact))
    if str(lead["id"]).lower() in rules.different_people:
        return Match()
    if namesakes or not complete:
        return Match(unsure=True, maybe=tuple(namesakes))
    return Match()


def contact_properties(lead: dict[str, Any], owner_id: str, rules: Rules) -> dict[str, str]:
    """A new contact from a lead. Nothing Tin doesn't know."""

    first, last = _names(lead.get("name") or "")
    values = {
        "firstname": first,
        "lastname": last,
        "email": _flat(lead.get("email")),
        "jobtitle": _flat(lead.get("position") or lead.get("headline"))[:200],
        "company": _flat(lead.get("company"))[:200],
        rules.linkedin_property: profile_url(lead.get("profile_url")) or "",
        "hubspot_owner_id": owner_id,
    }
    return {key: value for key, value in values.items() if value}


def note_body(lead: dict[str, Any], thread: list[dict[str, Any]], link: str) -> str:
    """The note, as the HTML HubSpot shows. Everything from outside is escaped."""

    parts = ["<p><strong>Lead from Tin</strong></p>"]
    parts += [
        f"<p><strong>{html.escape(label)}:</strong> {html.escape(text)}</p>"
        for label, text in crm_handover.facts(lead)
    ]
    profile = profile_url(lead.get("profile_url"))
    if profile:
        parts.append(f'<p><a href="{html.escape(profile)}">LinkedIn profile</a></p>')
    if thread:
        lines = "".join(f"<li>{html.escape(line)}</li>" for line in crm_handover.said(thread))
        parts.append(f"<p><strong>LinkedIn conversation:</strong></p><ul>{lines}</ul>")
    parts.append(_tin_link(link))
    return "".join(parts)


def _tin_link(link: str) -> str:
    return f'<p><a href="{html.escape(link)}">Open in Tin</a></p>'


def _mark(lead: dict[str, Any]) -> str:
    """What says a note or task is this lead's: their id in the link back to Tin."""

    return f"person={lead['id']}"


def _stamp(at: datetime) -> str:
    return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


async def hand_over(
    client: Any,
    rules: Rules,
    items: list[tuple[dict[str, Any], list[dict[str, Any]], str]],
    *,
    accounts: dict[str, str],
    send: bool,
    done: Callable[[UUID], Awaitable[None]],
    heartbeat: Callable[[Any], None] | None = None,
) -> list[dict[str, str]]:
    """Match each lead and, when sending, add it. Returns one row a lead for the report, with
    ids and links only. `done` marks a lead handed over in Tin as soon as it is in HubSpot."""

    check_accounts(rules, accounts)
    owners = await client.owners()
    wanted = {rules.default_owner, *rules.by_linkedin.values()}
    missing = sorted(wanted - set(owners))
    if missing:
        raise WorkflowInputError(
            f"{PATH} names {', '.join(missing)}, who isn't a user in this HubSpot account"
        )
    rows = []
    for index, (lead, thread, link) in enumerate(items):
        owner = owner_of(lead, rules, accounts)
        step = next_step(lead, thread)
        # The report is a project file: it says the step without the person's name.
        said = step.replace(_flat(lead.get("name")) or "this lead", "them")
        row = {"link": link, "owner": owner, "step": said, "contacts": ""}
        rows.append(row)
        found = await match(client, lead, rules)
        if heartbeat:
            heartbeat({"lead": index + 1})
        if found.unsure or not (_flat(lead.get("name")) or lead.get("email")):
            row["outcome"], row["contacts"] = "unsure", " ".join(found.maybe[:5])
            continue
        row["outcome"] = "existing" if found.contact else "new"
        row["contacts"] = found.contact or ""
        if not send:
            continue
        try:
            row["contacts"] = await _add(
                client, rules, lead, thread, link, found.contact, owners[owner], step
            )
        except HubSpotWriteRefused:
            row["outcome"] = "refused"
            continue
        await done(lead["id"])
    return rows


async def _add(client, rules, lead, thread, link, contact, owner_id, step) -> str:
    has_note = has_task = False
    if contact is None:
        contact = await client.create_contact(contact_properties(lead, owner_id, rules))
    else:
        notes, tasks = await client.activity_bodies(contact)
        has_note = any(_mark(lead) in text for text in notes)
        has_task = any(_mark(lead) in text for text in tasks)
    now = datetime.now(UTC)
    if not has_note:
        await client.add_note(
            contact,
            {
                "hs_timestamp": _stamp(now),
                "hs_note_body": note_body(lead, thread, link),
                "hubspot_owner_id": owner_id,
            },
        )
    if not has_task:
        await client.add_task(
            contact,
            {
                "hs_timestamp": _stamp(now + DUE),
                "hs_task_subject": step[:250],
                "hs_task_body": _tin_link(link),
                "hs_task_status": "NOT_STARTED",
                "hs_task_type": "TODO",
                "hubspot_owner_id": owner_id,
            },
        )
    return contact


OUTCOMES = {
    "new": "New contact",
    "existing": "Already a contact",
    "unsure": "Check who this is",
    "refused": "HubSpot refused it",
}


def counts_of(rows: list[dict[str, str]], *, send: bool) -> dict[str, Any]:
    """What Temporal carries: numbers only."""

    counts: dict[str, Any] = {name: 0 for name in OUTCOMES}
    for row in rows:
        counts[row["outcome"]] += 1
    return {**counts, "send": send}


def summary(counts: dict[str, Any]) -> str:
    ready = counts["new"] + counts["existing"]
    if counts["send"]:
        ready = counts.get("handed", ready)
        line = f"{ready:,} {'lead' if ready == 1 else 'leads'} handed over to HubSpot"
    else:
        line = f"Preview: {ready:,} {'lead is' if ready == 1 else 'leads are'} ready for HubSpot"
    if counts["unsure"]:
        line += f", {counts['unsure']:,} to check first"
    if counts["refused"]:
        line += f", {counts['refused']:,} HubSpot didn't accept"
    return line + "."


def report(
    counts: dict[str, Any], rows: list[dict[str, str]], *, run_id: UUID, portal: Any, at: str
) -> str:
    """crm/handover.md: a row a lead, by links, with no names or other details of people."""

    lines = [
        "# Leads for HubSpot",
        "",
        summary(counts),
        "",
        f"{at[:16].replace('T', ' ')} UTC, run `{run_id}`."
        + ("" if counts["send"] else " Nothing was written to HubSpot."),
    ]
    if rows:
        lines += [
            "",
            "| Lead | HubSpot | Owner | Next step |",
            "| --- | --- | --- | --- |",
        ]
    room, listed = ROWS_BYTES, 0
    for row in sorted(rows, key=lambda row: FIRST.index(row["outcome"])):
        contacts = " ".join(
            f"[contact](https://app.hubspot.com/contacts/{portal}/record/0-1/{item})"
            for item in row["contacts"].split()
        )
        state = OUTCOMES[row["outcome"]] + (f": {contacts}" if contacts else "")
        line = f"| [Open in Tin]({row['link']}) | {state} | {row['owner']} | {row['step']} |"
        room -= len(line.encode()) + 1
        if room < 0:
            break
        lines.append(line)
        listed += 1
    if listed < len(rows):
        lines += ["", f"{len(rows) - listed:,} more aren't listed here; they are in Leads."]
    earlier = counts.get("handed", 0) - counts["new"] - counts["existing"]
    if earlier > 0:
        lines += ["", f"{earlier:,} more went over before this run was interrupted."]
    if counts["unsure"]:
        lines += [
            "",
            "To settle a lead to check: if it is the same person, add their LinkedIn profile to "
            f"the HubSpot contact. If not, add the lead's id to `different_people` in {PATH}.",
        ]
    return "\n".join(lines) + "\n"
