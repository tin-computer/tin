"""Leads and Campaigns as project members read and change them, for HTTP and MCP alike.

Every person in People is a lead: open until someone hands them over or closes them. The Leads
list filters, sorts and pages in SQL, so a project with tens of thousands of imported
connections lists as fast as a small one. A lead's pane is People's own panel with the lead's
status and campaign on top (`card`). Campaigns are in `campaigns`.
"""

from __future__ import annotations

import csv
import io
import json
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from uuid import UUID

from tin_lite import (
    campaigns,
    customers,
    people_icp,
    people_intent,
    posthog_visits,
    record_degrees,
    visit_engagement,
)
from tin_lite import linkedin_requests as requests
from tin_lite import outreach_numbers as numbers
from tin_lite import people_records as records
from tin_lite.connection_collection_connection import linkedin_accounts
from tin_lite.people_service import PeopleError, first_names

PAGE = 50
MAX_PAGE = 200
# Leads one call changes: the same as tag_people.
CHANGE_LIMIT = 1000
# A CSV of leads read from the project's Files: its size and its rows.
CSV_BYTES = 1_000_000
CSV_ROWS = 1000
# A CSV's column names (lowercase, spaces as underscores) and the field each fills.
CSV_COLUMNS = {
    "linkedin": "linkedin_url",
    "linkedin_url": "linkedin_url",
    "profile_url": "linkedin_url",
    "url": "linkedin_url",
    "email": "email",
    "name": "name",
    "company": "company",
    "title": "position",
    "position": "position",
    "headline": "headline",
    "location": "location",
}
# What a lead `enroll` didn't refuse reads. Anything else is why it did ("closed" there is a
# refusal; as a status change's line it is the change made).
ENROLLED = ("enrolled", "already")
GONE = "not in Leads"
STATUS_WORDS = {"open": "Open", "handed_over": "Handed over", "closed": "Closed"}
CLOSE_WORDS = {
    "not_a_fit": "not a fit",
    "dont_contact": "do not contact",
    "lost": "lost",
    "excluded_company": "excluded company",
    "customer": "a customer",
}
# A lead has a good fit and shows interest now; everyone else still open is a prospect.
STAGES = ("lead", "prospect")
_LEAD = (
    f"(r.lead_status = 'open' AND COALESCE(fit.value_number, 0) >= {people_icp.GOOD} "
    f"AND COALESCE(intent.value_number, 0) >= {people_intent.LEAD})"
)
# Where a lead first came from, by the workflow that first wrote them.
SOURCES = {
    "social.linkedin_engagers": "Post engagers",
    "social.linkedin_profile_viewers": "Profile viewers",
    "social.linkedin_connections": "Connections",
    "rb2b": "Website visitors",
    "people.rb2b_visitor": "Website visitors",
    "people.crm_sync": "CRM",
    "product.visitor_journeys": "Website visitors",
    "github_star": "GitHub stars",
    records.IMPORT_SOURCE: "Import",
    records.ADD_SOURCE: "Added",
    "social.linkedin_requests": "Connection requests",
}
# A lead's source as the list names it, in SQL, so sources one label covers (three kinds of
# website visitor) sort and group as one. Labels and keys are code's own constants.
SOURCE_LABEL = (
    "lower(CASE r.source "
    + " ".join(f"WHEN '{key}' THEN '{label}'" for key, label in SOURCES.items())
    + " ELSE r.source END)"
)
# Why someone a campaign lists is no longer in it, when their own status doesn't say.
LEFT = {
    "moved": "In another campaign",
    "removed_by_member": "Removed",
    "undeliverable": "Not accepted",
}
# Archived campaigns are deleted ones: never listed.
LISTED_STATUSES = ("active", "paused", "finished")
# What a sort key orders by. Every order ends on the record's id, so pages never overlap.
SORTS = {
    "name": "lower(name.value_text)",
    "title": "lower(COALESCE(pos.value_text, head.value_text))",
    "company": "lower(comp.value_text)",
    "fit": "fit.value_number",
    "icp": "lower(icp.value_text)",
    "added": "r.created_at",
    "engaged": "r.last_engaged_at",
    "source": SOURCE_LABEL,
    "campaign": "lower(k.name)",
    "location": "lower(loc.value_text)",
    "status": "array_position(ARRAY['open', 'handed_over', 'closed'], r.lead_status)",
    # The closest anyone on the team is to them.
    "degree": record_degrees.CLOSEST,
    "intent": "intent.value_number",
    # A company's headcount, whether People keeps it as a number or as "51-200".
    "company_size": (
        "COALESCE(staff.value_number, "
        "NULLIF(substring(staff.value_text from '[0-9]+'), '')::numeric)"
    ),
    "industry": "lower(ind.value_text)",
}
ASCENDING = (
    "name",
    "icp",
    "title",
    "company",
    "source",
    "campaign",
    "location",
    "status",
    "degree",
    "industry",
)

_FROM = """
    FROM records r
    LEFT JOIN record_values name ON name.record_id = r.id AND name.field = 'name'
    LEFT JOIN record_values pos ON pos.record_id = r.id AND pos.field = 'position'
    LEFT JOIN record_values head ON head.record_id = r.id AND head.field = 'headline'
    LEFT JOIN record_values comp ON comp.record_id = r.id AND comp.field = 'company'
    LEFT JOIN record_values loc ON loc.record_id = r.id AND loc.field = 'location'
    LEFT JOIN record_values fit ON fit.record_id = r.id AND fit.field = 'fit_score'
    LEFT JOIN record_values icp ON icp.record_id = r.id AND icp.field = 'icp'
    LEFT JOIN record_values intent ON intent.record_id = r.id AND intent.field = 'intent_score'
    LEFT JOIN record_values staff ON staff.record_id = r.id AND staff.field = 'company_staff'
    LEFT JOIN record_values ind ON ind.record_id = r.id AND ind.field = 'industry'
    LEFT JOIN campaign_enrollments e ON e.record_id = r.id AND e.ended_at IS NULL
    LEFT JOIN campaigns k ON k.id = e.campaign_id
    WHERE r.project_id = $1 AND r.type = 'person' AND r.merged_into IS NULL"""


def source_label(source: str | None) -> str:
    return SOURCES.get(
        source or "", (source or "").rsplit(".", 1)[-1].replace("_", " ").capitalize()
    )


def _like(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _filters(filters: dict[str, Any]) -> tuple[str, list[Any]]:
    """The WHERE clauses and their arguments, from $2 on."""

    clauses: list[str] = []
    args: list[Any] = []

    def arg(value: Any) -> str:
        args.append(value)
        return f"${len(args) + 1}"

    status = filters.get("status") or "open"
    if status != "all":
        if status not in records.LEAD_STATUSES:
            raise PeopleError(422, "A lead's status is open, handed_over or closed.")
        clauses.append(f"r.lead_status = {arg(status)}")
    query = " ".join(str(filters.get("query") or "").split())[:200]
    if query:
        like = arg(_like(query))
        clauses.append(
            f"(name.value_text ILIKE {like} OR comp.value_text ILIKE {like} "  # noqa: S608
            f"OR pos.value_text ILIKE {like} OR head.value_text ILIKE {like} "
            "OR EXISTS (SELECT 1 FROM record_identifiers i "
            "WHERE i.record_id = r.id "
            f"AND i.kind = 'email' AND i.value ILIKE {like}))"
        )
    company = " ".join(str(filters.get("company") or "").split())[:200]
    if company:
        clauses.append(f"comp.value_text ILIKE {arg(_like(company))}")
    campaign = filters.get("campaign")
    if campaign == "none":
        clauses.append("e.campaign_id IS NULL")
    elif campaign == "any":
        clauses.append("e.campaign_id IS NOT NULL")
    elif campaign:
        try:
            clauses.append(f"e.campaign_id = {arg(UUID(str(campaign)))}")
        except ValueError:
            raise PeopleError(422, "That isn't a campaign.") from None
    fit_min = filters.get("fit_min")
    if fit_min is not None:
        if not people_icp.on_scale(fit_min):
            raise PeopleError(422, people_icp.SCALE)
        clauses.append(f"fit.value_number >= {arg(fit_min)}")
    source = filters.get("source")
    if source:
        keys = [key for key, label in SOURCES.items() if label == source or key == source]
        clauses.append(f"r.source = ANY({arg(keys or [str(source)])}::text[])")
    tag = filters.get("tag")
    if tag:
        clauses.append(
            "EXISTS (SELECT 1 FROM record_tags t WHERE t.record_id = r.id "  # noqa: S608
            f"AND lower(t.tag) = lower({arg(records.clean_tag(tag))}))"
        )
    if filters.get("engaged"):
        clauses.append("r.last_engaged_at IS NOT NULL")
    since = filters.get("engaged_since")
    if since is not None:
        clauses.append(f"r.last_engaged_at >= {arg(since)}")
    if filters.get("visited"):
        clauses.append(
            "EXISTS (SELECT 1 FROM record_events v JOIN records m ON m.id = v.record_id "
            "WHERE v.project_id = r.project_id AND v.kind = 'visited' "
            "AND COALESCE(m.merged_into, m.id) = r.id)"
        )
    visited_since = filters.get("visited_since")
    if visited_since not in (None, ""):
        # Their own visits and their company's, as `visited` reads them.
        clauses.append(
            "EXISTS (SELECT 1 FROM record_events v JOIN records m "  # noqa: S608
            "ON m.id = v.record_id "
            "WHERE v.project_id = r.project_id AND v.kind = 'visited' "
            "AND COALESCE(m.merged_into, m.id) = r.id "
            f"AND COALESCE(v.occurred_at, v.recorded_at) >= {arg(day_start(visited_since))})"
        )
    intent_min = filters.get("intent_min")
    if intent_min is not None:
        if type(intent_min) is not int or not 0 <= intent_min <= people_intent.INTENT_MOST:
            raise PeopleError(422, "Intent goes from 0 to 99.")
        clauses.append(f"COALESCE(intent.value_number, 0) >= {arg(intent_min)}")
    stage = filters.get("stage")
    if stage:
        if stage not in STAGES:
            raise PeopleError(422, "Stage is lead or prospect.")
        clauses.append(_LEAD if stage == "lead" else f"r.lead_status = 'open' AND NOT {_LEAD}")
    degree = filters.get("degree")
    if degree is not None:
        if type(degree) is not int or degree not in (1, 2, 3):
            raise PeopleError(422, "Degree is 1, 2 or 3.")
        clauses.append(f"{record_degrees.CLOSEST} = {arg(degree)}")
    sender = filters.get("sender")
    if sender:
        clauses.append(f"k.sender = {arg(str(sender))}")
    return "".join(f" AND {clause}" for clause in clauses), args


def day_start(value: Any) -> datetime:
    """An ISO date or time as a moment: a date is its first minute, no zone is UTC."""

    if isinstance(value, datetime):
        found = value
    elif isinstance(value, date):
        found = datetime.combine(value, time.min)
    else:
        try:
            found = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        except ValueError:
            raise PeopleError(422, "Give the date as YYYY-MM-DD.") from None
    return found if found.tzinfo else found.replace(tzinfo=UTC)


def _order(
    sort: str | None, descending: bool | None, group: str | None, stage: str | None = None
) -> str:
    """Best fit first, then whoever engaged last, unless a column is chosen. Among leads, who
    all fit, the most interested come first."""

    default = "fit.value_number DESC NULLS LAST, r.last_engaged_at DESC NULLS LAST"
    if stage == "lead":
        default = f"intent.value_number DESC NULLS LAST, {default}"
    parts = []
    if group == "company":
        parts.append("lower(comp.value_text) ASC NULLS LAST")
    elif group == "source":
        parts.append(f"{SOURCE_LABEL} ASC NULLS LAST")
    elif group == "icp":
        # ICP 1, ICP 2, ..., then "none" (outside every ICP), then the not yet rated.
        parts.append("lower(icp.value_text) ASC NULLS LAST")
    elif group == "added":
        # Newest day first. Days are UTC days, as the list's day bands read them.
        parts.append("date_trunc('day', r.created_at AT TIME ZONE 'UTC') DESC")
    elif group not in (None, "", "none"):
        raise PeopleError(422, "Leads group by company, source, ICP or added date, or not at all.")
    if sort:
        if sort not in SORTS:
            raise PeopleError(422, f"Leads sort by {', '.join(SORTS)}.")
        down = (sort not in ASCENDING) if descending is None else descending
        parts.append(f"{SORTS[sort]} {'DESC' if down else 'ASC'} NULLS LAST")
    parts += [default, "r.created_at DESC", "r.id"]
    return ", ".join(parts)


async def page(
    conn,
    project_id: UUID,
    *,
    filters: dict[str, Any] | None = None,
    sort: str | None = None,
    descending: bool | None = None,
    group: str | None = None,
    limit: int = PAGE,
    offset: int = 0,
) -> dict[str, Any]:
    """One page of leads and how many match."""

    where, args = _filters(filters or {})
    limit = max(1, min(int(limit), MAX_PAGE))
    offset = max(0, int(offset))
    rows = await conn.fetch(
        f"""SELECT r.id, r.source, r.created_at, r.lead_status, r.close_reason, r.status_note,
                r.last_engaged_at, r.last_engaged_kind,
                name.value_text AS name, pos.value_text AS position,
                head.value_text AS headline, comp.value_text AS company,
                loc.value_text AS location, fit.value_number AS fit, fit.reason AS fit_reason,
                fit.set_by_kind AS fit_set_by_kind, icp.value_text AS icp,
                intent.value_number AS intent, intent.reason AS intent_reason,
                {_LEAD} AS is_lead,
                staff.value_text AS staff_text, staff.value_number AS staff_number,
                ind.value_text AS industry,
                e.campaign_id, k.name AS campaign, k.sender, k.tag AS campaign_tag,
                count(*) OVER () AS total
            {_FROM}{where}
            ORDER BY {_order(sort, descending, group, (filters or {}).get("stage"))}
            LIMIT ${len(args) + 2} OFFSET ${len(args) + 3}""",  # noqa: S608 - whitelisted parts
        project_id,
        *args,
        limit,
        offset,
    )
    total = rows[0]["total"] if rows else 0
    if not rows and offset:
        total = await conn.fetchval(
            f"SELECT count(*) {_FROM}{where}",  # noqa: S608 - whitelisted parts
            project_id,
            *args,
        )
    leads = [dict(row) for row in rows]
    for lead in leads:
        lead.pop("total")
    await _details(conn, project_id, leads)
    return {"leads": leads, "total": total, "limit": limit, "offset": offset}


async def _details(conn, project_id: UUID, leads: list[dict[str, Any]]) -> None:
    """What only the page's own rows need: how each is recognized, who on the team is
    connected to them, their visits, and what they last did."""

    ids = [lead["id"] for lead in leads]
    if not ids:
        return
    found: dict[UUID, dict[str, Any]] = {
        lead_id: {"identifiers": {}, "connected": [], "visits": 0, "last": None} for lead_id in ids
    }
    for row in await conn.fetch(
        "SELECT record_id, kind, min(value) AS value FROM record_identifiers "
        "WHERE record_id = ANY($1::uuid[]) GROUP BY 1, 2",
        ids,
    ):
        found[row["record_id"]]["identifiers"][row["kind"]] = row["value"]
    for row in await conn.fetch(
        "SELECT record_id, member FROM record_relationships "
        "WHERE record_id = ANY($1::uuid[]) AND state = 'connected'",
        ids,
    ):
        found[row["record_id"]]["connected"].append(row["member"])
    for row in await conn.fetch(
        """SELECT COALESCE(m.merged_into, m.id) AS person, e.kind, e.detail, e.run_id,
               COALESCE(e.occurred_at, e.recorded_at) AS at,
               CASE WHEN e.kind = 'new_connection' THEN split_part(e.event_key, ':', 3) END
                   AS key_member
           FROM record_events e JOIN records m ON m.id = e.record_id
           WHERE e.project_id = $1 AND COALESCE(m.merged_into, m.id) = ANY($2::uuid[])
             AND e.kind = ANY($3::text[])
           ORDER BY COALESCE(e.occurred_at, e.recorded_at) DESC""",
        project_id,
        ids,
        list(records.ENGAGED),
    ):
        detail = json.loads(row["detail"]) if isinstance(row["detail"], str) else row["detail"]
        if row["kind"] == "visited" and detail.get("source") == records.COMPANY_VISIT:
            continue
        entry = found[row["person"]]
        if row["kind"] == "visited":
            entry["visits"] += 1
            entry.setdefault("last_visit", row["at"])
        if entry["last"] is None:
            pages = records.visit_pages(detail) if row["kind"] == "visited" else []
            entry["last"] = {
                "kind": row["kind"],
                "at": row["at"],
                "member": detail.get("member") or row["key_member"],
                "run_id": row["run_id"],
                "page": pages[-1]["path"] if pages else "",
                "company_page": detail.get("company_page") is True,
            }
    runs = await records._run_writers(
        conn,
        {str(e["last"]["run_id"]) for e in found.values() if e["last"] and e["last"]["run_id"]},
    )
    for lead in leads:
        entry = found[lead["id"]]
        lead["profile_url"] = records.profile_link(entry["identifiers"])
        lead["email"] = entry["identifiers"].get("email", "")
        lead["connected"] = entry["connected"]
        lead["visits"] = entry["visits"]
        lead["last_visit"] = entry.get("last_visit")
        last = entry["last"]
        if last:
            last["member"] = records._event_member(last["member"], last.pop("run_id"), runs)
        lead["last"] = last


def engaged_text(last: dict[str, Any] | None, visits: int, who: str | None) -> str:
    """What the lead last did, for the list's hover: "Commented on Jake's post", or their
    visits and the last page."""

    if not last:
        return ""
    whose = f"{who}’s" if who and who != "you" else "your" if who else "a"
    kind = last["kind"]
    # A post of the company page is nobody's own.
    post = "a company page post" if last.get("company_page") else f"{whose} post"
    if kind == "visited":
        count = f"{visits} visit{'' if visits == 1 else 's'}"
        return f"{count} · last: {last['page']}" if last.get("page") else count
    return {
        "reacted": f"Reacted to {post}",
        "commented": f"Commented on {post}",
        "viewed": f"Viewed {whose} profile",
        "accepted": f"Accepted {whose} connection request",
        "new_connection": f"Became {whose} new connection",
        "starred": "Starred on GitHub",
        "replied": f"Replied to {who}" if who else "Replied",
    }.get(kind, kind)


async def _no_customer(conn, project_id: UUID, person_id: UUID, member: str) -> bool:
    """Someone closed as a customer who is opened again isn't one; whether this opened them."""

    closed_as_one = await conn.fetchval(
        "SELECT close_reason = 'customer' FROM records WHERE id = $1",
        await records.current(conn, project_id, person_id),
    )
    if closed_as_one:
        await customers.mark(conn, project_id, [person_id], False, member=member)
    return bool(closed_as_one)


class Leads:
    def __init__(self, database, storage=None, profiles=None):
        self.db, self.storage, self.profiles = database, storage, profiles

    async def _project(self, project_id: UUID, viewer: str):
        if not await self.db.has_project_access(project_id=project_id, clerk_user_id=viewer):
            raise PeopleError(404, "project not found")
        project = await self.db.get_project(project_id)
        if project is None:
            raise PeopleError(404, "project not found")
        return project

    async def _names(self, viewer: str, members: set[str]) -> dict[str, str]:
        """Each member's first name; the viewer reads "You" when their account has none."""

        names = await first_names(self.profiles, {m for m in members if m})
        if viewer in members and viewer not in names:
            names[viewer] = "You"
        return names

    async def _members(self, project_id: UUID, viewer: str) -> list[dict[str, Any]]:
        """Who can send a campaign: the project's members who connected their LinkedIn here,
        the viewer first, by first name. `linkedin` is the account each connected, which tells
        apart two teammates with one first name. A member with no LinkedIn here has nothing
        to send from, so isn't offered."""

        accounts = {
            item["account"]: item for item in await linkedin_accounts(self.db, project_id, viewer)
        }
        names = await self._names(viewer, set(accounts))
        return [
            {
                "id": member,
                "name": names.get(member, "A teammate"),
                "you": member == viewer,
                "linkedin": account["linkedin"] or None,
            }
            for member, account in accounts.items()
        ]

    async def list(
        self,
        project_id: UUID,
        viewer: str,
        *,
        filters: dict[str, Any] | None = None,
        sort: str | None = None,
        descending: bool | None = None,
        group: str | None = None,
        limit: int = PAGE,
        offset: int = 0,
    ) -> dict[str, Any]:
        project = await self._project(project_id, viewer)
        async with self.db.pool.acquire() as conn:
            try:
                found = await page(
                    conn,
                    project.id,
                    filters=filters,
                    sort=sort,
                    descending=descending,
                    group=group,
                    limit=limit,
                    offset=offset,
                )
            except records.RecordError:
                raise PeopleError(422, "That tag isn't a label Tin keeps.") from None
            listed = await campaigns.listed(conn, project.id)
            degrees = await record_degrees.for_records(
                conn,
                project.id,
                [lead["id"] for lead in found["leads"]],
                senders={lead["id"]: lead["sender"] for lead in found["leads"] if lead["sender"]},
            )
            everyone = await conn.fetchval(
                "SELECT count(*) FROM records WHERE project_id = $1 AND type = 'person' "
                "AND merged_into IS NULL",
                project.id,
            )
        leads = found["leads"]
        members = {c["sender"] for c in listed} | {lead["sender"] for lead in leads}
        members |= {m for lead in leads for m in lead["connected"]}
        members |= {lead["last"]["member"] for lead in leads if lead["last"]}
        members |= {degree["member"] for degree in degrees.values()}
        names = await self._names(viewer, {m for m in members if m})
        rows = []
        for lead in leads:
            last = lead["last"]
            who = None
            if last and last["member"]:
                who = "you" if last["member"] == viewer else names.get(last["member"], "a teammate")
            # 1st degree as Tin knows it: connected to the campaign's sender when the lead is
            # in one, else to anyone on the team.
            connected = lead["connected"]
            first = lead["sender"] in connected if lead["sender"] else bool(connected)
            via = [names.get(m, "a teammate") for m in connected]
            degree = degrees.get(lead["id"])
            rows.append(
                {
                    "id": lead["id"],
                    # Someone the product knows only by email reads as that email.
                    "name": lead["name"] or lead["email"] or "",
                    "title": lead["position"] or lead["headline"] or "",
                    "company": lead["company"] or "",
                    "location": lead["location"] or "",
                    # Empty on a project whose People has neither field.
                    "company_size": _staff(lead["staff_text"], lead["staff_number"]),
                    "industry": lead["industry"] or "",
                    "profile_url": lead["profile_url"],
                    "has_email": bool(lead["email"]),
                    "status": lead["lead_status"],
                    "close_reason": lead["close_reason"],
                    "status_note": lead["status_note"],
                    "fit": int(lead["fit"]) if lead["fit"] is not None else None,
                    "fit_reason": lead["fit_reason"] or "",
                    "fit_by_member": lead["fit_set_by_kind"] == "member",
                    # Which of the project's ICPs they match, as People's ICP column shows it;
                    # "none" when the rating found them outside every one.
                    "icp": lead["icp"] or "",
                    # 0 to 99, from what they and others at their company did lately
                    # (people_intent); the reason says what counted.
                    "intent": int(lead["intent"] or 0),
                    "intent_reason": lead["intent_reason"] or "",
                    "stage": (
                        None
                        if lead["lead_status"] != "open"
                        else "lead"
                        if lead["is_lead"]
                        else "prospect"
                    ),
                    "added_at": lead["created_at"],
                    "source": source_label(lead["source"]),
                    "engaged_at": lead["last_engaged_at"],
                    "engaged": engaged_text(last, lead["visits"], who) if last else "",
                    "visits": lead["visits"],
                    "last_visit": lead["last_visit"],
                    # The campaign sender's degree when the lead is in one and Tin read it,
                    # else the closest anyone on the team is.
                    "degree": degree["degree"] if degree else 1 if first else None,
                    "via": degree["via"] if degree else "1st" if first else "",
                    "degree_of": (names.get(degree["member"], "a teammate") if degree else None),
                    "connected_to": via,
                    "campaign_id": lead["campaign_id"],
                    "campaign": lead["campaign"],
                    # The campaign also takes a People tag's people.
                    "campaign_tag": bool(lead["campaign_tag"]),
                    "sender": names.get(lead["sender"], "A teammate") if lead["sender"] else None,
                }
            )
        return {
            "leads": rows,
            "total": found["total"],
            "everyone": everyone,
            "limit": found["limit"],
            "offset": found["offset"],
            "next": found["offset"] + len(rows)
            if found["offset"] + len(rows) < found["total"]
            else None,
            "ratings": {str(n): label for n, label in people_icp.BY_HAND.items()},
            "campaigns": [
                {
                    "id": c["id"],
                    "name": c["name"],
                    "sender": names.get(c["sender"], "A teammate"),
                    "status": c["status"],
                    # Set on a campaign that also takes a People tag's people.
                    "tag": c["tag"],
                }
                for c in listed
            ],
            "sources": sorted(set(SOURCES.values())),
        }

    async def card(self, project_id: UUID, person_id: UUID, viewer: str) -> dict[str, Any]:
        """The lead parts of a person's pane: status, the campaign they're in (or were last
        in) with its steps and dates, and what the sender and they wrote each other."""

        project = await self._project(project_id, viewer)
        async with self.db.pool.acquire() as conn:
            target = await records.current(conn, project.id, person_id)
            if target is None:
                raise PeopleError(404, "This person is no longer in this project.")
            row = await conn.fetchrow(
                "SELECT lead_status, close_reason, status_note, status_set_by_kind, "
                "status_set_by, status_set_at, source FROM records WHERE id = $1",
                target,
            )
            enrolled = await campaigns.of_lead(conn, project.id, target)
            campaign = thread = None
            if enrolled:
                campaign = await campaigns.get(conn, project.id, enrolled["campaign_id"])
            sent, saved = [], []
            if campaign:
                thread = await campaigns.thread(conn, project.id, campaign["sender"], target)
                sent = await campaigns.sent_messages(conn, enrolled["enrollment_id"])
                saved = await campaigns.steps(conn, campaign)
            listed = await campaigns.listed(conn, project.id)
            degrees = await record_degrees.for_record(conn, project.id, target)
            seen = await posthog_visits.events_of(conn, project.id, target)
            mutual = None
            if campaign:
                mutual = await record_degrees.mutual_name(
                    conn, project.id, target, campaign["sender"]
                )
        members = {c["sender"] for c in listed} | {degree["member"] for degree in degrees}
        measured = None
        if seen:
            buying = (
                await posthog_visits.buying_pages(self.storage, project)
                if self.storage is not None
                else visit_engagement.BUYING_PAGES
            )
            measured = visit_engagement.measures(seen, buying=buying)["numbers"]
        if row["status_set_by_kind"] == "member":
            members.add(row["status_set_by"])
        names = await self._names(viewer, members)
        by = None
        if row["status_set_by"]:
            by = (
                "Tin"
                if row["status_set_by_kind"] == "run"
                else "you"
                if row["status_set_by"] == viewer
                else names.get(row["status_set_by"], "a teammate")
            )
        card: dict[str, Any] = {
            "id": target,
            "status": row["lead_status"],
            "close_reason": row["close_reason"],
            "status_note": row["status_note"],
            "status_by": by,
            "status_at": row["status_set_at"],
            "source": source_label(row["source"]),
            # How each of their own visits arrived ("Google search"), by the visit's time.
            "visit_sources": _visit_sources(seen),
            # Their visits in numbers. None for someone Tin never saw do anything.
            "engagement": measured,
            # Each teammate's degree with them, closest first: "2nd · via Mark and 11 others".
            "degrees": [
                {
                    "member": "you"
                    if degree["member"] == viewer
                    else names.get(degree["member"], "a teammate"),
                    "degree": degree["degree"],
                    "via": degree["via"],
                    "mutuals": [
                        {key: mutual_[key] for key in ("name", "profile_url") if mutual_.get(key)}
                        for mutual_ in degree["mutuals"][:5]
                    ],
                }
                for degree in degrees
            ],
            "campaign": None,
            "campaigns": [
                {"id": c["id"], "name": c["name"], "tag": c["tag"], "status": c["status"]}
                for c in listed
            ],
        }
        if campaign and enrolled:
            sender = names.get(campaign["sender"], "A teammate")
            messages = []
            if enrolled["note"] and enrolled["sent_at"]:
                messages.append(
                    {
                        "by": sender,
                        "at": enrolled["sent_at"],
                        "body": enrolled["note"],
                        "ours": True,
                        "what": "with the request",
                    }  # fmt: skip
                )
            note = " ".join((enrolled["note"] or "").split())
            for message in thread or []:
                # LinkedIn shows an accepted request's note in the thread again.
                if note and " ".join(message["body"].split()) == note:
                    continue
                ours = message["direction"] != "inbound"
                messages.append(
                    {
                        "by": sender if ours else None,
                        "at": message["created_at"],
                        "body": message["body"],
                        "ours": ours,
                        "what": "",
                    }  # fmt: skip
                )
            # A campaign message the inbox read hasn't caught up with yet still shows.
            seen = {" ".join(message["body"].split()) for message in thread or []}
            for message in sent:
                if " ".join(message["body"].split()) not in seen:
                    messages.append(
                        {
                            "by": sender,
                            "at": message["at"],
                            "body": message["body"],
                            "ours": True,
                            "what": "may have gone" if message["status"] == "uncertain" else "",
                        }
                    )
            messages.sort(key=lambda message: message["at"])
            running = enrolled["ended_at"] is None and campaign["status"] == "active"
            if running:
                due = campaigns.next_step(saved, enrolled, datetime.now(UTC))
                if due["action"] == "message" or (
                    due["action"] == "wait" and due["why"] == "delay"
                ):
                    step = [s for s in saved if s["kind"] != "connection_request"][
                        len(enrolled.get("message_times") or [])
                    ]
                    body, _missing = campaigns.fill(
                        step["body"],
                        {
                            "first_name": campaigns.first_name(enrolled["name"]),
                            "company": enrolled["company"] or "",
                            "title": enrolled["position"] or "",
                            "mutual_name": mutual or "",
                        },
                    )
                    messages.append(
                        {
                            "by": sender,
                            "at": due.get("until") and _on_day(due["until"]),
                            "body": body,
                            "ours": True,
                            "planned": True,
                            "what": "planned",
                        }
                    )
            card["campaign"] = {
                "id": campaign["id"],
                "name": campaign["name"],
                "sender": sender,
                "in_it": enrolled["ended_at"] is None,
                "ended": enrolled["end_reason"],
                "why": enrolled["reason"],
                "state": enrolled["state"],
                "tag": bool(campaign["tag"]),
                "steps": _steps(enrolled, saved if running else None, datetime.now(UTC)),
                "messages": messages,
                "thread_url": next((m["url"] for m in thread or [] if m.get("url")), None),
            }
        return card

    async def change(
        self,
        project_id: UUID,
        viewer: str,
        person_ids: list[UUID],
        *,
        status: str | None = None,
        close_reason: str | None = None,
        note: str = "",
        campaign: Any = None,
        reason: str = "",
        customer: bool | None = None,
    ) -> dict[str, Any]:
        """Change many leads at once: their status (closing asks for a reason; `open` reopens),
        their campaign (`"none"` takes them out, and Tin won't enroll them again on its own),
        or whether they are a customer (People's own mark: it closes them as a customer, and
        unmarking opens them again; closing one as "customer" and reopening one set it too. A
        customer leaves their campaign and no request of theirs still waiting goes out, and
        everyone else at their company is one too: `covered` counts who that added).
        Returns what happened to each in `results`, and in `refused` only those a change was
        refused for, with why. When a call changes several things, a lead's line is the last
        one: customer, then status, then campaign."""

        project = await self._project(project_id, viewer)
        if not 0 < len(person_ids) <= CHANGE_LIMIT:
            raise PeopleError(422, f"Change 1 to {CHANGE_LIMIT:,} leads at a time.")
        if status is None and campaign is None and customer is None:
            raise PeopleError(422, "Name a status, a campaign or a customer mark to change.")
        if customer is not None and type(customer) is not bool:
            raise PeopleError(422, "customer is true or false.")
        if status == "closed" and close_reason == "customer":
            customer = True
        results: dict[str, str] = {}
        refused: dict[str, str] = {}
        covered = 0

        def said(outcome: dict[str, str], done: tuple[str, ...] | None = None) -> None:
            """Keep each lead's line; one that isn't `done` (any but GONE by default) is
            also a refusal."""

            results.update(outcome)
            for key, words in outcome.items():
                if words == GONE or (done is not None and words not in done):
                    refused[key] = words

        async with self.db.pool.acquire() as conn:
            if customer is not None:
                # The mark People's own panel sets: a member's value, which no run replaces, and
                # everyone else at their company with them.
                done = await customers.mark(conn, project.id, person_ids, customer, member=viewer)
                covered = done["covered"]
                said({str(person_id): GONE for person_id in done["gone"]})
                words = "a customer now" if customer else "not a customer now"
                said({str(person_id): words for person_id in done["marked"]})
            if status is not None:
                if status not in records.LEAD_STATUSES:
                    raise PeopleError(422, "A lead's status is open, handed_over or closed.")
                if status == "closed" and close_reason not in records.CLOSE_REASONS:
                    raise PeopleError(
                        422, f"Say why it's closed: {', '.join(records.CLOSE_REASONS)}."
                    )
                for person_id in person_ids:
                    try:
                        opened = (
                            status == "open"
                            and customer is None
                            and await _no_customer(conn, project.id, person_id, viewer)
                        )
                        changed = await records.set_lead_status(
                            conn,
                            project.id,
                            person_id,
                            status,
                            set_by_kind="member",
                            set_by=viewer,
                            close_reason=close_reason if status == "closed" else None,
                            note=note,
                        )
                    except records.RecordError:
                        said({str(person_id): GONE})
                        continue
                    if changed or opened or str(person_id) not in results:
                        words = STATUS_WORDS[status].lower() if changed or opened else "unchanged"
                        said({str(person_id): words})
                if status != "open":
                    # Nothing more goes out to a lead someone took over or closed.
                    await campaigns.leave(conn, project.id, person_ids, status)
            if campaign is not None:
                try:
                    if campaign in ("none", ""):
                        await campaigns.leave(conn, project.id, person_ids, "removed_by_member")
                        said({str(p): "no campaign" for p in person_ids})
                    else:
                        said(
                            await campaigns.enroll(
                                conn,
                                project.id,
                                UUID(str(campaign)),
                                person_ids,
                                by_kind="member",
                                by=viewer,
                                reason=reason,
                            ),
                            ENROLLED,
                        )
                except ValueError as error:
                    if isinstance(error, campaigns.CampaignError):
                        raise PeopleError(
                            404 if error.code == "not_found" else 409, error.message
                        ) from None
                    raise PeopleError(422, "That isn't a campaign.") from None
        return {"results": results, "refused": refused, "covered": covered}

    # Campaigns.

    async def campaigns(
        self,
        project_id: UUID,
        viewer: str,
        *,
        sender: str | None = None,
        query: str = "",
        status: str | None = None,
    ) -> dict[str, Any]:
        project = await self._project(project_id, viewer)
        if status and status not in LISTED_STATUSES:
            raise PeopleError(422, f"A listed campaign is {', '.join(LISTED_STATUSES)}.")
        async with self.db.pool.acquire() as conn:
            listed = [
                c
                for c in await campaigns.listed(conn, project.id)
                if not status or c["status"] == status
            ]
            counted = await numbers.of_campaigns(
                conn, project.id, [c["id"] for c in listed], datetime.now(UTC)
            )
            shapes = await campaigns.shapes(conn, listed)
            # The only cap on requests today is the sender's, shared by all their campaigns.
            sendings = {
                member: await requests.sending(conn, project.id, member)
                for member in {c["sender"] for c in listed}
            }
            runs = {
                member: await campaigns.run_of(conn, project.id, member)
                for member in {c["sender"] for c in listed}
            }
        members = await self._members(project.id, viewer)
        names = {m["id"]: m["name"] for m in members}
        names.update(await self._names(viewer, {c["sender"] for c in listed} - set(names)))
        words = query.casefold().strip()
        rows = [
            {
                **self._campaign_row(c, names, counted[c["id"]]),
                "sequence": shapes[c["id"]],
                "daily_cap": sendings[c["sender"]]["daily_cap"],
                "daily_run": _daily_run(runs[c["sender"]]),
                "sending_off": _sending_off(sendings[c["sender"]]),
            }
            for c in listed
            if (not sender or c["sender"] == sender)
            and (not words or words in c["name"].casefold())
        ]
        return {"campaigns": rows, "senders": members}

    def _campaign_row(self, campaign: dict, names: dict[str, str], counts: dict) -> dict[str, Any]:
        rule = campaigns.rule_of(campaign)
        return {
            "id": campaign["id"],
            "name": campaign["name"],
            "status": campaign["status"],
            "sender": names.get(campaign["sender"], "A teammate"),
            "sender_id": campaign["sender"],
            "tag": campaign["tag"],
            "rule": rule,
            "rule_words": campaigns.rule_words(rule) if rule else None,
            "created_at": campaign["created_at"],
            **counts,
        }

    async def campaign(self, project_id: UUID, campaign_id: UUID, viewer: str) -> dict[str, Any]:
        """One campaign: its line, its saved sequence, its people with where each stands, and
        the replies."""

        project = await self._project(project_id, viewer)
        async with self.db.pool.acquire() as conn:
            found = await campaigns.get(conn, project.id, campaign_id)
            if found is None:
                raise PeopleError(404, "This campaign is no longer here.")
            people = await campaigns.people(conn, project.id, campaign_id)
            counts = await numbers.of_campaigns(conn, project.id, [found["id"]], datetime.now(UTC))
            sequence = await campaigns.steps(conn, found)
            degrees = await record_degrees.for_records(
                conn,
                project.id,
                [person["record_id"] for person in people],
                senders={person["record_id"]: found["sender"] for person in people},
            )
            daily = await campaigns.run_of(conn, project.id, found["sender"])
            sending = await requests.sending(conn, project.id, found["sender"])
            cap = sending["daily_cap"]
        names = await self._names(
            viewer, {found["sender"]} | {degree["member"] for degree in degrees.values()}
        )
        order = _send_order(people)
        rows = [
            {
                "id": person["record_id"],
                "name": person["name"] or "",
                "company": person["company"] or "",
                "title": person["position"] or person["headline"] or "",
                "profile_url": records.profile_link(
                    {
                        k: v
                        for k, v in (
                            ("linkedin_member", person["linkedin_member"]),
                            ("linkedin_slug", person["slug"]),
                        )
                        if v
                    }
                ),
                # With the campaign's sender when Tin read it; else connected to them is 1st,
                # else the closest anyone on the team is, named in `degree_of`.
                **_sender_degree(person, degrees.get(person["record_id"]), names),
                "fit": int(person["fit"]) if person["fit"] is not None else None,
                "order": order.get(person["enrollment_id"]),
                "state": person["state"],
                "state_at": person["state_at"],
                "in_it": person["ended_at"] is None,
                "left": None
                if person["end_reason"] == "undeliverable"
                and person["request_status"] == "accepted"
                else LEFT.get(person["end_reason"]),
                "status": person["lead_status"],
                "close_reason": person["close_reason"],
                "reply": person["reply_body"],
                "replied_at": person["replied_at"],
                "thread_url": person["reply_url"],
            }
            for person in people
        ]
        # Who is next first, in the order the daily run takes them; then everyone else.
        rows.sort(key=lambda row: (row["order"] is None, row["order"] or 0))
        return {
            **self._campaign_row(found, names, counts[found["id"]]),
            "description": found["description"] or "",
            "pace": _pace(found, sequence, people, cap, daily),
            "sequence": campaigns.shape(sequence),
            "daily_cap": cap,
            "steps": sequence,
            "personalize": bool(found["personalize"]),
            # The saved workflow that sends this campaign's steps each day, if there is one.
            "daily_run": _daily_run(daily),
            "sending_off": _sending_off(sending),
            "variables": list(campaigns.VARIABLES),
            "leads": rows[: campaigns.PEOPLE_PAGE * 10],
            "replies": [row for row in rows if row["replied_at"]],
        }

    async def create_campaign(
        self,
        project_id: UUID,
        viewer: str,
        *,
        name: Any,
        sender: Any,
        steps: Any = None,
        rule: Any = None,
    ) -> dict[str, Any]:
        project = await self._project(project_id, viewer)
        members = {m.clerk_user_id for m in await self.db.list_project_members(project.id)}
        if sender not in members:
            raise PeopleError(422, "Pick the teammate whose LinkedIn sends this campaign.")
        try:
            async with self.db.pool.acquire() as conn, conn.transaction():
                campaign_id = await campaigns.create(
                    conn, project.id, name=name, sender=sender, member=viewer
                )
                if steps:
                    await campaigns.save_steps(conn, project.id, campaign_id, steps, member=viewer)
                if rule:
                    await campaigns.set_rule(conn, project.id, campaign_id, rule)
        except campaigns.CampaignError as error:
            raise _refused(error) from None
        return await self.campaign(project.id, campaign_id, viewer)

    async def update_campaign(
        self,
        project_id: UUID,
        campaign_id: UUID,
        viewer: str,
        *,
        name: Any = None,
        status: str | None = None,
        personalize: bool | None = None,
        sender: Any = None,
        description: Any = None,
        rule: Any = None,
    ) -> dict[str, Any] | None:
        """Rename, pause, resume or archive (the screen's Delete), say whether Tin adapts
        each message to the person, change whose LinkedIn sends it (`change_sender`: only
        a paused campaign nothing went out from yet), write its description ("" clears
        it), or set the `rule` that says which leads the daily run puts in it ({} clears
        it). Archived answers None."""

        project = await self._project(project_id, viewer)
        if sender is not None:
            members = {m.clerk_user_id for m in await self.db.list_project_members(project.id)}
            if sender not in members:
                raise PeopleError(422, "Pick the teammate whose LinkedIn sends this campaign.")
        try:
            async with self.db.pool.acquire() as conn, conn.transaction():
                if await campaigns.get(conn, project.id, campaign_id) is None:
                    raise PeopleError(404, "This campaign is no longer here.")
                if sender is not None:
                    # Before a status in the same call: the sender changes while it is paused.
                    await change_sender(conn, project.id, campaign_id, sender)
                if name is not None:
                    await campaigns.rename(conn, project.id, campaign_id, name)
                if personalize is not None:
                    await campaigns.set_personalize(conn, project.id, campaign_id, personalize)
                if description is not None:
                    await campaigns.describe(conn, project.id, campaign_id, description)
                if rule is not None:
                    await campaigns.set_rule(conn, project.id, campaign_id, rule)
                if status is not None:
                    await campaigns.set_status(conn, project.id, campaign_id, status)
        except campaigns.CampaignError as error:
            raise _refused(error) from None
        if status == "archived":
            return None
        return await self.campaign(project.id, campaign_id, viewer)

    async def save_sequence(
        self, project_id: UUID, campaign_id: UUID, viewer: str, steps: Any
    ) -> dict[str, Any]:
        project = await self._project(project_id, viewer)
        no_reply_rule(steps)
        try:
            async with self.db.pool.acquire() as conn:
                await campaigns.save_steps(conn, project.id, campaign_id, steps, member=viewer)
        except campaigns.CampaignError as error:
            raise _refused(error) from None
        return await self.campaign(project.id, campaign_id, viewer)

    async def preview(
        self,
        project_id: UUID,
        campaign_id: UUID,
        viewer: str,
        steps: Any,
        person_id: UUID | None = None,
    ) -> dict[str, Any]:
        """The steps' words filled for one lead of the campaign, without saving: the one
        named, else the next one due. What Tin can't fill for them is named in `missing`."""

        project = await self._project(project_id, viewer)
        try:
            checked = campaigns.checked_steps(steps)
        except campaigns.CampaignError as error:
            raise _refused(error) from None
        async with self.db.pool.acquire() as conn:
            campaign = await campaigns.get(conn, project.id, campaign_id)
            if campaign is None:
                raise PeopleError(404, "This campaign is no longer here.")
            people = [
                p
                for p in await campaigns.people(conn, project.id, campaign_id)
                if p["ended_at"] is None
            ]
            waiting = sorted(people, key=lambda p: (p["state"] != "queued", p["enrolled_at"]))
            lead = (
                next((p for p in waiting if p["record_id"] == person_id), None)
                if person_id
                else None
            )
            lead = lead or (waiting[0] if waiting else None)
            mutual = (
                await record_degrees.mutual_name(
                    conn, project.id, lead["record_id"], campaign["sender"]
                )
                if lead
                else None
            )
        values = {
            "first_name": campaigns.first_name(lead["name"]) if lead else "",
            "company": (lead or {}).get("company") or "",
            "title": (lead or {}).get("position") or "",
            "mutual_name": mutual or "",
        }
        filled = []
        for step in checked:
            body, missing = campaigns.fill(step["body"], values)
            filled.append({**step, "body": body, "missing": missing})
        return {
            "steps": filled,
            "person": {"id": lead["record_id"], "name": lead["name"] or ""} if lead else None,
            "people": [{"id": p["record_id"], "name": p["name"] or ""} for p in waiting[:50]],
        }

    # What MCP adds to the two screens: the same reads and writes, shaped for an agent.

    async def lead(self, project_id: UUID, person_id: UUID, viewer: str) -> dict[str, Any]:
        """Everything a lead's pane shows: People's own panel (fields with reasons, notes,
        visits with pages and recordings, timeline) and the lead's `card` under `lead`."""

        from tin_lite.people_service import People

        person = await People(self.db, self.storage, self.profiles).get(
            project_id, person_id, viewer
        )
        return {**person, "lead": await self.card(project_id, person_id, viewer)}

    async def add_to_campaign(
        self,
        project_id: UUID,
        campaign_id: UUID,
        viewer: str,
        person_ids: list[UUID],
        *,
        reason: str = "",
    ) -> dict[str, Any]:
        """Enroll many leads in one campaign, each out of the one they were in: `change`
        with a campaign, so `campaigns.enroll` decides who it takes."""

        return await self.change(
            project_id, viewer, person_ids, campaign=str(campaign_id), reason=reason
        )

    async def remove_from_campaign(
        self, project_id: UUID, campaign_id: UUID, viewer: str, person_ids: list[UUID]
    ) -> dict[str, Any]:
        """End these leads' enrollments in this campaign and no other (`removed_by_member`:
        Tin won't enroll them again on its own). What waited for them in the sender's line
        doesn't go."""

        project = await self._project(project_id, viewer)
        if not 0 < len(person_ids) <= CHANGE_LIMIT:
            raise PeopleError(422, f"Change 1 to {CHANGE_LIMIT:,} leads at a time.")
        results: dict[str, str] = {}
        async with self.db.pool.acquire() as conn, conn.transaction():
            if await campaigns.get(conn, project.id, campaign_id) is None:
                raise PeopleError(404, "This campaign is no longer here.")
            targets: dict[UUID, UUID] = {}
            for person_id in dict.fromkeys(person_ids):
                target = await records.current(conn, project.id, person_id)
                if target is None:
                    results[str(person_id)] = "not in Leads"
                else:
                    targets[person_id] = target
            inside = {
                row["record_id"]
                for row in await conn.fetch(
                    """SELECT record_id FROM campaign_enrollments
                       WHERE project_id = $1 AND campaign_id = $2 AND ended_at IS NULL
                         AND record_id = ANY($3::uuid[]) FOR UPDATE""",
                    project.id,
                    campaign_id,
                    list(targets.values()),
                )
            }
            if inside:
                await campaigns.leave(conn, project.id, list(inside), "removed_by_member")
            for person_id, target in targets.items():
                results[str(person_id)] = "removed" if target in inside else "not in this campaign"
        return {
            "results": results,
            "refused": {key: words for key, words in results.items() if words != "removed"},
        }

    async def replies(
        self,
        project_id: UUID,
        viewer: str,
        *,
        campaign_id: UUID | None = None,
        since: Any = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        """Who wrote back, newest first: the Replies tab of one campaign, or of every campaign
        listed. `since` keeps replies from that day on, `status` the leads who are now open,
        handed_over or closed."""

        project = await self._project(project_id, viewer)
        if status and status not in records.LEAD_STATUSES:
            raise PeopleError(422, "A lead's status is open, handed_over or closed.")
        after = day_start(since) if since not in (None, "") else None
        async with self.db.pool.acquire() as conn:
            if campaign_id is None:
                listed = await campaigns.listed(conn, project.id)
            else:
                found = await campaigns.get(conn, project.id, campaign_id)
                if found is None:
                    raise PeopleError(404, "This campaign is no longer here.")
                listed = [found]
            by_id = {campaign["id"]: campaign for campaign in listed}
            people = [
                (by_id[person["campaign_id"]], person)
                for person in await campaigns.people_of(conn, project.id, list(by_id))
                if person["replied_at"] is not None
                and (after is None or person["replied_at"] >= after)
                and (not status or person["lead_status"] == status)
            ]
        names = await self._names(viewer, {campaign["sender"] for campaign in listed})
        rows = [
            {
                "person_id": person["record_id"],
                "name": person["name"] or "",
                "company": person["company"] or "",
                "title": person["position"] or person["headline"] or "",
                "reply": person["reply_body"],
                "replied_at": person["replied_at"],
                "status": person["lead_status"],
                "close_reason": person["close_reason"],
                "campaign_id": campaign["id"],
                "campaign": campaign["name"],
                "sender": names.get(campaign["sender"], "A teammate"),
                "thread_url": person["reply_url"],
            }
            for campaign, person in people
        ]
        rows.sort(key=lambda row: row["replied_at"], reverse=True)
        return {"replies": rows, "total": len(rows)}

    async def preview_person(
        self, project_id: UUID, campaign_id: UUID, viewer: str, steps: Any, person_id: UUID
    ) -> dict[str, Any]:
        """The steps' words filled for one person in People, in the campaign or not, without
        saving. What Tin can't fill for them is named in each step's `missing`."""

        project = await self._project(project_id, viewer)
        no_reply_rule(steps)
        try:
            checked = campaigns.checked_steps(steps)
        except campaigns.CampaignError as error:
            raise _refused(error) from None
        async with self.db.pool.acquire() as conn:
            campaign = await campaigns.get(conn, project.id, campaign_id)
            if campaign is None:
                raise PeopleError(404, "This campaign is no longer here.")
            target = await records.current(conn, project.id, person_id)
            if target is None:
                raise PeopleError(404, "This person is no longer in this project.")
            known = {
                row["field"]: row["value_text"]
                for row in await conn.fetch(
                    "SELECT field, value_text FROM record_values WHERE record_id = $1 "
                    "AND field = ANY($2::text[])",
                    target,
                    ["name", "company", "position"],
                )
            }
            mutual = await record_degrees.mutual_name(conn, project.id, target, campaign["sender"])
        values = {
            "first_name": campaigns.first_name(known.get("name")),
            "company": known.get("company") or "",
            "title": known.get("position") or "",
            "mutual_name": mutual or "",
        }
        filled = []
        for step in checked:
            body, missing = campaigns.fill(step["body"], values)
            filled.append({**step, "body": body, "missing": missing})
        return {
            "steps": filled,
            "person": {"id": target, "name": known.get("name") or ""},
            "saved": False,
        }

    async def import_leads(
        self,
        project_id: UUID,
        viewer: str,
        *,
        people: Any = None,
        csv_path: str | None = None,
        tags: Any = (),
        campaign_id: UUID | None = None,
        reason: str = "",
    ) -> dict[str, Any]:
        """Add people as leads with People's own `add_people` (matched by link or email,
        never duplicated), from a list or from a CSV in the project's Files, and optionally
        enroll them in a campaign. A list item is a LinkedIn profile link, or a row
        `add_people` takes (`title`, `profile_url` and `url` are read as `position` and
        `linkedin_url`)."""

        from tin_lite.people_service import People

        project = await self._project(project_id, viewer)
        if (people is None) == (csv_path is None):
            raise PeopleError(422, "Give people or a csv path, one of the two.")
        if campaign_id is not None:
            # Before anyone is added: a campaign that can't take people refuses the import.
            async with self.db.pool.acquire() as conn:
                campaign = await campaigns.get(conn, project.id, campaign_id)
            if campaign is None:
                raise PeopleError(404, "This campaign is no longer here.")
        if csv_path is not None:
            people = csv_people(await self._file(project, csv_path))
        if not isinstance(people, list):
            raise PeopleError(422, "people is a list.")
        rows = []
        for item in people:
            if isinstance(item, str):
                item = {"linkedin_url": item}
            elif isinstance(item, dict):
                item = dict(item)
                for key, field in (
                    ("title", "position"),
                    ("profile_url", "linkedin_url"),
                    ("url", "linkedin_url"),
                ):
                    if item.get(key) and not item.get(field):
                        item[field] = item[key]
            rows.append(item)
        added = await People(self.db, self.storage, self.profiles).add_people(
            project.id, viewer, rows, tags=tags
        )
        if campaign_id is not None and added["person_ids"]:
            enrolled = await self.change(
                project.id,
                viewer,
                [UUID(person_id) for person_id in dict.fromkeys(added["person_ids"])],
                campaign=str(campaign_id),
                reason=reason or "Imported for this campaign",
            )
            added["campaign"] = enrolled
        return added

    async def _file(self, project, path: str) -> bytes:
        """One of the project's files, as read_project_file reads it, up to CSV_BYTES."""

        from tin_lite.project_files import safe_project_file_path

        if self.storage is None or not isinstance(path, str) or not safe_project_file_path(path):
            raise PeopleError(422, "That isn't a path in the project's Files.")
        paths, revision = await self.storage.list_canonical_files(
            repo_id=project.state_repo_id, branch=project.canonical_branch
        )
        if path not in paths:
            raise PeopleError(404, "No file at that path in the project's Files.")
        content = await self.storage.read_canonical_artifact(
            repo_id=project.state_repo_id, commit_sha=revision, path=path
        )
        if len(content) > CSV_BYTES:
            raise PeopleError(422, "That file is over 1 MB. Split it and import each part.")
        return content


def csv_people(content: bytes) -> list[dict[str, str]]:
    """A CSV's rows as `add_people` takes them. Its first row names the columns: any of
    linkedin, linkedin_url, profile_url or url; email; name; company; title or position;
    headline; location. Other columns are left out; a row with nothing in it is skipped."""

    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise PeopleError(422, "That file isn't UTF-8 text.") from None
    try:
        table = [row for row in csv.reader(io.StringIO(text, newline="")) if any(row)]
    except csv.Error:
        raise PeopleError(422, "That file doesn't read as a CSV.") from None
    if not table:
        raise PeopleError(422, "That CSV is empty.")
    header = [CSV_COLUMNS.get("_".join(name.lower().split())) for name in table[0]]
    if "linkedin_url" not in header and "email" not in header:
        raise PeopleError(
            422, "The CSV's first row needs a linkedin, profile_url, url or email column."
        )
    if len(table) - 1 > CSV_ROWS:
        raise PeopleError(
            422, f"That CSV has over {CSV_ROWS:,} rows. Split it and import each part."
        )
    people = []
    for row in table[1:]:
        person: dict[str, str] = {}
        for field, value in zip(header, row, strict=False):
            if field and value.strip() and field not in person:
                person[field] = value.strip()
        people.append(person)
    return people


def no_reply_rule(steps: Any) -> None:
    """Refuse a follow-up asked to go even after a reply. A reply takes the lead out of the
    campaign, so the run could never send it: `only_if_no_reply` is true on every follow-up
    (`campaigns.checked_steps` saves it so) and means nothing on the other steps."""

    if not isinstance(steps, list):
        return
    for number, step in enumerate(steps, start=1):
        if not isinstance(step, dict) or step.get("only_if_no_reply") is None:
            continue
        if type(step["only_if_no_reply"]) is not bool:
            raise PeopleError(422, f"Step {number}: only_if_no_reply is true or false.")
        if step.get("kind") == "follow_up" and not step["only_if_no_reply"]:
            raise PeopleError(
                422,
                f"Step {number}: a follow-up only goes to someone who hasn't replied. A reply "
                "takes the lead out of the campaign, so only_if_no_reply can't be false.",
            )


def _daily_run(run: dict[str, Any] | None) -> dict[str, Any] | None:
    """The sender's daily campaigns run as a campaign's row and page say it, or none."""

    if run is None:
        return None
    return {
        "status": run["status"],
        "scheduled": run["scheduled"],
        "next_run_at": run["next_run_at"],
    }


def _sending_off(sending: dict[str, Any]) -> bool:
    """Whether the sender turned their LinkedIn sending off on this project (or never agreed
    to the terms it runs under now). Their daily run then queues no request and sends no
    message (`ConnectionRequests._may_queue`, `linkedin_messages`), whatever the campaign
    says. A sender who never set it isn't off: it turns on with their first requests."""

    return bool(sending["set"] and not sending["on"])


async def change_sender(conn, project_id: UUID, campaign_id: UUID, sender: str) -> None:
    """Hand a campaign to another teammate's LinkedIn. Only while it is paused and nothing of
    it went out or waits under the sender it has: a request or message already sent can't be
    followed up from someone else's inbox."""

    campaign = await conn.fetchrow(
        "SELECT * FROM campaigns WHERE project_id = $1 AND id = $2 FOR UPDATE",
        project_id,
        campaign_id,
    )
    if campaign is None or campaign["status"] == "archived":
        raise campaigns.CampaignError("not_found", "This campaign is no longer here.")
    if campaign["sender"] == sender:
        return
    if campaign["status"] != "paused":
        raise campaigns.CampaignError("conflict", "Pause the campaign before changing its sender.")
    out = await conn.fetchval(
        """SELECT EXISTS (
               SELECT 1 FROM linkedin_requests q
               JOIN linkedin_request_batches b ON b.id = q.batch_id
               WHERE b.campaign_id = $1
                 AND q.status NOT IN ('proposed', 'declined', 'lapsed', 'not_sent'))
            OR EXISTS (
               SELECT 1 FROM linkedin_messages m
               WHERE m.campaign_id = $1
                 AND m.status IN ('queued', 'sending', 'sent', 'uncertain'))""",
        campaign_id,
    )
    if out:
        raise campaigns.CampaignError(
            "conflict",
            "This campaign already sent or queued requests or messages from its sender's "
            "LinkedIn, so its sender stays. Make a new campaign for the other teammate.",
        )
    await conn.execute(
        "UPDATE campaigns SET sender = $2, updated_at = now() WHERE id = $1", campaign_id, sender
    )


def _steps(
    enrolled: dict[str, Any],
    saved: list[dict[str, Any]] | None = None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """The pane's four steps with their dates: a filled dot once it happened. With the
    campaign's `saved` sequence (a lead still in a running campaign), a step that hasn't
    happened carries the day it is planned for and `planned`; one with no day yet, such as a
    message waiting for the request to be accepted, carries none."""

    dates = campaigns.step_dates(enrolled)
    planned = _planned(enrolled, saved, now or datetime.now(UTC)) if saved else {}
    labels = {
        "queued": "Queued",
        "sent": "Sent",
        "followed_up": "Followed up",
        "replied": "Replied",
    }
    return [
        {
            "key": key,
            "label": labels[key],
            "at": dates[key] if dates[key] is not None else planned.get(key),
            "done": dates[key] is not None,
            "planned": dates[key] is None and key in planned,
        }
        for key in campaigns.STATES
    ]


def _on_day(until: datetime) -> datetime:
    """Midday of the day a step may go, which starts at midnight in the project's time zone, so
    the pane names the same day to a viewer some hours behind."""

    return until + timedelta(hours=12)


def _planned(
    enrolled: dict[str, Any], saved: list[dict[str, Any]], now: datetime
) -> dict[str, datetime]:
    """When the lead's next message is planned, and the one after it, as the pane's steps:
    the days `campaigns.next_step` would wait, from what already went. An overdue message
    reads today: it goes with the sender's next run."""

    dates = campaigns.step_dates(enrolled)
    # Asked from the far past, next_step answers with the day the next message is due.
    due = campaigns.next_step(saved, enrolled, datetime.min.replace(tzinfo=UTC))
    if due["action"] == "wait" and due["why"] == "refused":
        # LinkedIn refused their request: it goes again that day.
        return {"sent": max(due["until"], now)}
    if due["action"] != "wait" or due.get("why") != "delay" or due.get("until") is None:
        return {}
    messages = [step for step in saved if step["kind"] != "connection_request"]
    had = len(enrolled.get("message_times") or [])
    at = _on_day(due["until"]) if due["until"] > now else now
    planned: dict[str, datetime] = {}
    if dates["sent"] is None:
        planned["sent"] = at
        if had + 1 < len(messages):
            planned["followed_up"] = at + timedelta(days=messages[had + 1]["delay_days"] or 0)
    elif dates["followed_up"] is None:
        planned["followed_up"] = at
    return planned


def _to_ask(person: dict[str, Any]) -> bool:
    """Whether the person's connection request is still to go. One LinkedIn refused waits weeks
    for its second try, so it isn't next in any order."""

    return (
        person["ended_at"] is None
        and person["state"] == "queued"
        and person.get("request_status") != "refused"
    )


def _send_order(people: list[dict[str, Any]]) -> dict[Any, int]:
    """Each person still waiting in a campaign, numbered from 1 in the order its sender's
    daily run takes them (`campaign_run.enrolled`: best fit first, then who joined first)."""

    waiting = [p for p in people if _to_ask(p)]
    waiting.sort(
        key=lambda p: (
            p["fit"] is None,
            -(p["fit"] or 0),
            p["enrolled_at"],
            p["enrollment_id"],
        )
    )
    return {p["enrollment_id"]: number for number, p in enumerate(waiting, start=1)}


def _pace(
    campaign: dict[str, Any],
    sequence: list[dict[str, Any]],
    people: list[dict[str, Any]],
    cap: int,
    daily: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """How a campaign's connection requests go out, for its header: how many people still
    wait for theirs, at the sender's daily cap from the daily run's next run, and the day the
    last one would go. None when nothing is going out (paused, no daily run, or a sequence
    that sends no request). The cap is the most a day; the run can send fewer when the week's
    target or the sender's other campaigns take the room."""

    if (
        campaign["status"] != "active"
        or not daily
        or daily["status"] != "active"
        or not daily["scheduled"]
        or not daily["next_run_at"]
        or not sequence
        or sequence[0]["kind"] != "connection_request"
        or cap < 1
    ):
        return None
    waiting = sum(1 for person in people if _to_ask(person))
    start = daily["next_run_at"]
    days = -(-waiting // cap)
    return {
        "waiting": waiting,
        "daily": cap,
        "from": start,
        "ends": start + timedelta(days=days - 1) if waiting else None,
    }


def _staff(text: str | None, number: Any) -> str:
    """A company's size as People keeps it: "51-200", or a headcount."""

    if text:
        return text
    return f"{int(number):,}" if number is not None else ""


def _visit_sources(seen: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each of the lead's own visits that says how it arrived: {at, source}."""

    found = []
    for event in seen:
        how = event["detail"].get("channel")
        if event["kind"] != "visited" or not isinstance(how, dict):
            continue
        if event["detail"].get("source") == records.COMPANY_VISIT:
            continue
        label = how.get("label")
        if how.get("kind") == "direct":
            label = "Direct"
        if isinstance(label, str) and label.strip():
            found.append({"at": event["at"], "source": " ".join(label.split())[:80]})
    return found


def _sender_degree(
    person: dict[str, Any], degree: dict[str, Any] | None, names: dict[str, str]
) -> dict[str, Any]:
    """A campaign row's degree badge and the words behind it."""

    if degree and degree["of_sender"]:
        return {"degree": degree["degree"], "via": degree["via"], "degree_of": None}
    if person["relationship"] == "connected":
        return {"degree": 1, "via": "1st", "degree_of": None}
    if degree:
        return {
            "degree": degree["degree"],
            "via": degree["via"],
            "degree_of": names.get(degree["member"], "a teammate"),
        }
    return {"degree": None, "via": "", "degree_of": None}


def _refused(error: campaigns.CampaignError) -> PeopleError:
    status = {"not_found": 404, "conflict": 409}.get(error.code, 422)
    return PeopleError(status, error.message)


def plain(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    raise TypeError(f"{type(value).__name__} isn't JSON")
