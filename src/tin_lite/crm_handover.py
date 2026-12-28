"""Hand Tin's leads over to the client's CRM: the write half of `people.crm_sync`.

A lead (a good fit who showed interest, still open) is added to the one list
`crm/universes.yaml` names under `handover`. Each arrives as a person on that list with one
note: why they fit, what they did, and what was written on LinkedIn. Then the lead is marked
handed over in Tin, so the number Tin reports equals the people it added. Tin matches a person
already in the CRM by LinkedIn profile and never changes their record; it only adds.

A lead goes over once: someone already on the list gets no second note. If a run stops between
the note and the list entry, the next run writes that one note again.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from tin_lite import campaigns, leads
from tin_lite import people_records as records
from tin_lite.attio_connection import AttioWriteRefused
from tin_lite.crm_sync import Plan, profile_url

# A runaway guard: a project has tens of open leads, not hundreds.
MAX_LEADS = leads.MAX_PAGE
NOTE_TITLE = "Lead from Tin"
THREAD_LIMIT = 6000
NO_GRANT = "Attio hasn't given Tin permission to add people; reconnect Attio in Integrations"


def person_values(lead: dict[str, Any]) -> dict[str, Any]:
    """A new Attio person from a lead: name, LinkedIn, role. Nothing Tin doesn't know."""

    name = " ".join(str(lead.get("name") or "").split())
    first, _, last = name.partition(" ")
    values: dict[str, Any] = {"linkedin": [lead["profile_url"]]}
    if name:
        values["name"] = [{"first_name": first, "last_name": last, "full_name": name}]
    role = lead.get("position") or lead.get("headline")
    if role:
        values["job_title"] = [str(role)[:200]]
    if lead.get("email"):
        values["email_addresses"] = [lead["email"]]
    return values


def facts(lead: dict[str, Any]) -> list[tuple[str, str]]:
    """What a CRM note says about the lead, as label and text: why they fit, what they did."""

    found = []
    fit = lead.get("fit")
    if fit is not None:
        reason = " ".join(str(lead.get("fit_reason") or "").split())
        found.append((f"Why a good fit ({int(fit)}/100)", reason or "no reason recorded"))
    did = " ".join(str(lead.get("intent_reason") or "").split()) or leads.engaged_text(
        lead.get("last"), lead.get("visits") or 0, None
    )
    if did:
        found.append(("What they did", did))
    if lead.get("campaign"):
        found.append(("Campaign", str(lead["campaign"])))
    return found


def said(thread: list[dict[str, Any]]) -> list[str]:
    """The LinkedIn conversation, one line a message, within the note's room."""

    lines = []
    room = THREAD_LIMIT
    for message in thread:
        who = "Them" if message.get("direction") == "inbound" else "Us"
        at = message["created_at"].strftime("%d %b") if message.get("created_at") else ""
        body = " ".join(str(message.get("body") or "").split())[:room]
        room -= len(body)
        lines.append(f"{who} ({at}): {body}" if at else f"{who}: {body}")
        if room <= 0:
            lines.append("(earlier messages are in Tin)")
            break
    return lines


def note(lead: dict[str, Any], thread: list[dict[str, Any]], *, link: str) -> str:
    """The note on the person, in Markdown: why they fit, what they did, what was said."""

    lines = [f"**{label}:** {text}" for label, text in facts(lead)]
    if thread:
        lines += ["", "**LinkedIn conversation:**", "", *(f"- {line}" for line in said(thread))]
    lines += ["", f"[Open in Tin]({link})"]
    return "\n".join(lines)


async def push(
    client: Any,
    list_slug: str,
    plan: Plan,
    items: list[tuple[dict[str, Any], str]],
    *,
    heartbeat=None,
) -> tuple[list[UUID], int]:
    """Add each lead (with its note) to the list. Returns the leads now in the CRM and how
    many Attio refused. A refused lead stays open and is tried again next run."""

    done: list[UUID] = []
    refused = 0
    for index, (lead, text) in enumerate(items):
        link = profile_url(lead.get("profile_url"))
        if not link:
            refused += 1
            continue
        try:
            record = plan.crm_people.get(link.lower())
            if record is None:
                record = await client.create_person(person_values({**lead, "profile_url": link}))
                plan.crm_people[link.lower()] = record
            if record not in plan.handed:
                await client.add_note(record, title=NOTE_TITLE, content=text)
                await client.put_on_list(list_slug, record)
                plan.handed.add(record)
        except AttioWriteRefused:
            refused += 1
            continue
        done.append(lead["id"])
        if heartbeat:
            heartbeat({"handed": index + 1})
    return done, refused


def conversation(
    enrolled: dict[str, Any] | None, thread: list[dict[str, Any]], sent: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """What was written, oldest first, as the lead's pane shows it: the request's note, the
    thread without LinkedIn's repeat of that note or empty messages, and campaign messages the
    inbox read hasn't caught up with."""

    def flat(text: Any) -> str:
        return " ".join(str(text or "").split())

    messages: list[dict[str, Any]] = []
    note = flat((enrolled or {}).get("note"))
    if note and (enrolled or {}).get("sent_at"):
        messages.append({"direction": "outbound", "body": note, "created_at": enrolled["sent_at"]})
    seen = set()
    for message in thread:
        body = flat(message.get("body"))
        seen.add(body)
        if body and body != note:
            messages.append({**message, "body": body})
    for message in sent:
        body = flat(message.get("body"))
        if body and body not in seen and body != note:
            messages.append({"direction": "outbound", "body": body, "created_at": message["at"]})
    return sorted(messages, key=lambda m: (m.get("created_at") is None, m.get("created_at")))


async def gather(
    conn, project_id: UUID, *, app_url: str
) -> list[tuple[dict[str, Any], list[dict[str, Any]], str]]:
    """Every open lead with its conversation and its link in Tin, read before anything is
    written."""

    page = await leads.page(conn, project_id, filters={"stage": "lead"}, limit=MAX_LEADS)
    items = []
    for lead in page["leads"]:
        thread: list[dict[str, Any]] = []
        enrolled = await campaigns.of_lead(conn, project_id, lead["id"])
        if enrolled and lead.get("sender"):
            thread = conversation(
                enrolled,
                await campaigns.thread(conn, project_id, lead["sender"], lead["id"]),
                await campaigns.sent_messages(conn, enrolled["enrollment_id"]),
            )
        link = f"{app_url.rstrip('/')}/leads?project={project_id}&person={lead['id']}"
        items.append((lead, thread, link))
    return items


async def collect(conn, project_id: UUID, *, app_url: str) -> list[tuple[dict[str, Any], str]]:
    """Every open lead with its note."""

    return [
        (lead, note(lead, thread, link=link))
        for lead, thread, link in await gather(conn, project_id, app_url=app_url)
    ]


async def mark(
    conn, project_id: UUID, run_id: UUID, done: list[UUID], *, crm: str = "Attio"
) -> int:
    """Mark the leads handed over, as a member's own handover does: they leave their campaign."""

    marked = 0
    for record_id in done:
        try:
            await records.set_lead_status(
                conn,
                project_id,
                record_id,
                "handed_over",
                set_by_kind="run",
                set_by=str(run_id),
                note=f"Added to {crm}",
            )
            marked += 1
        except records.RecordError:
            continue
    if done:
        await campaigns.leave(conn, project_id, done, "handed_over")
    return marked
