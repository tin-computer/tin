"""Leads and Campaigns as project members read and change them, for HTTP and MCP alike.

Every person in People is a lead: open until someone hands them over or closes them. The Leads
list filters, sorts and pages in SQL, so a project with tens of thousands of imported
connections lists as fast as a small one. A lead's pane is People's own panel with the lead's
status and campaign on top (`card`). Campaigns are in `campaigns`.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from tin_lite import campaigns, people_icp, posthog_visits, record_degrees, visit_engagement
from tin_lite import people_records as records
from tin_lite.people_service import PeopleError, first_names

PAGE = 50
MAX_PAGE = 200
# Leads one call changes: the same as tag_people.
CHANGE_LIMIT = 1000
STATUS_WORDS = {"open": "Open", "handed_over": "Handed over", "closed": "Closed"}
CLOSE_WORDS = {
    "not_a_fit": "not a fit",
    "dont_contact": "do not contact",
    "lost": "lost",
    "excluded_company": "excluded company",
}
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
# What a sort key orders by. Every order ends on the record's id, so pages never overlap.
SORTS = {
    "name": "lower(name.value_text)",
    "title": "lower(COALESCE(pos.value_text, head.value_text))",
    "company": "lower(comp.value_text)",
    "fit": "fit.value_number",
    "added": "r.created_at",
    "engaged": "r.last_engaged_at",
    "source": "r.source",
    "campaign": "lower(k.name)",
    "location": "lower(loc.value_text)",
    "status": "array_position(ARRAY['open', 'handed_over', 'closed'], r.lead_status)",
    # The closest anyone on the team is to them.
    "degree": record_degrees.CLOSEST,
    "engagement": "eng.value_number",
    # A company's headcount, whether People keeps it as a number or as "51-200".
    "company_size": (
        "COALESCE(staff.value_number, "
        "NULLIF(substring(staff.value_text from '[0-9]+'), '')::numeric)"
    ),
    "industry": "lower(ind.value_text)",
}
ASCENDING = (
    "name",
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
    LEFT JOIN record_values fit ON fit.record_id = r.id AND fit.field = 'icp_fit'
    LEFT JOIN record_values eng ON eng.record_id = r.id AND eng.field = 'engagement'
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
            f"(name.value_text ILIKE {like} OR comp.value_text ILIKE {like} "
            f"OR pos.value_text ILIKE {like} OR head.value_text ILIKE {like})"
        )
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
        if type(fit_min) is not int or fit_min not in people_icp.RATINGS:
            raise PeopleError(422, "Fit goes from 1 to 4.")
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
    engagement_min = filters.get("engagement_min")
    if engagement_min is not None:
        if type(engagement_min) is not int or not 0 <= engagement_min <= 100:
            raise PeopleError(422, "Engagement goes from 0 to 100.")
        clauses.append(f"eng.value_number >= {arg(engagement_min)}")
    degree = filters.get("degree")
    if degree is not None:
        if type(degree) is not int or degree not in (1, 2, 3):
            raise PeopleError(422, "Degree is 1, 2 or 3.")
        clauses.append(f"{record_degrees.CLOSEST} = {arg(degree)}")
    sender = filters.get("sender")
    if sender:
        clauses.append(f"k.sender = {arg(str(sender))}")
    return "".join(f" AND {clause}" for clause in clauses), args


def _order(sort: str | None, descending: bool | None, group: str | None) -> str:
    """Best fit first, then whoever engaged last, unless a column is chosen."""

    default = "fit.value_number DESC NULLS LAST, r.last_engaged_at DESC NULLS LAST"
    parts = []
    if group == "company":
        parts.append("lower(comp.value_text) ASC NULLS LAST")
    elif group not in (None, "", "none"):
        raise PeopleError(422, "Leads group by company, or not at all.")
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
                fit.set_by_kind AS fit_set_by_kind,
                eng.value_number AS engagement, eng.reason AS engagement_reason,
                staff.value_text AS staff_text, staff.value_number AS staff_number,
                ind.value_text AS industry,
                e.campaign_id, k.name AS campaign, k.sender, k.tag AS campaign_tag,
                count(*) OVER () AS total
            {_FROM}{where}
            ORDER BY {_order(sort, descending, group)}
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
    if kind == "visited":
        count = f"{visits} visit{'' if visits == 1 else 's'}"
        return f"{count} · last: {last['page']}" if last.get("page") else count
    return {
        "reacted": f"Reacted to {whose} post",
        "commented": f"Commented on {whose} post",
        "viewed": f"Viewed {whose} profile",
        "accepted": f"Accepted {whose} connection request",
        "new_connection": f"Became {whose} new connection",
        "starred": "Starred on GitHub",
        "replied": f"Replied to {who}" if who else "Replied",
    }.get(kind, kind)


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
        """Who can send a campaign: the project's members, by first name."""

        members = [m.clerk_user_id for m in await self.db.list_project_members(project_id)]
        names = await self._names(viewer, set(members))
        return [
            {"id": member, "name": names.get(member, "A teammate"), "you": member == viewer}
            for member in members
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
                    "name": lead["name"] or "",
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
                    # 0 to 100, from their site visits and what they did on LinkedIn; the
                    # reason lists its parts.
                    "engagement": (
                        int(lead["engagement"]) if lead["engagement"] is not None else None
                    ),
                    "engagement_reason": lead["engagement_reason"] or "",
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
                    # A tag campaign takes its tag's people; the list can't take one out.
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
            "ratings": {str(n): label for n, label in people_icp.RATINGS.items()},
            "campaigns": [
                {
                    "id": c["id"],
                    "name": c["name"],
                    "sender": names.get(c["sender"], "A teammate"),
                    "status": c["status"],
                    # A tag campaign takes its tag's people; a lead can't be put in it by hand.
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
        engagement = None
        if seen:
            buying = (
                await posthog_visits.buying_pages(self.storage, project)
                if self.storage is not None
                else visit_engagement.BUYING_PAGES
            )
            engagement = visit_engagement.engagement(seen, buying=buying)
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
            # Their attention as code counts it: the score, its parts, and the numbers behind
            # it. None for someone Tin never saw do anything.
            "engagement": (
                {
                    "score": engagement["score"],
                    "reason": engagement["reason"],
                    "parts": engagement["parts"],
                    **engagement["numbers"],
                }
                if engagement
                else None
            ),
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
                            "at": due.get("until"),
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
    ) -> dict[str, Any]:
        """Change many leads at once: their status (closing asks for a reason; `open` reopens),
        or their campaign (`"none"` takes them out, and Tin won't enroll them again on its
        own). Returns what happened to each."""

        project = await self._project(project_id, viewer)
        if not 0 < len(person_ids) <= CHANGE_LIMIT:
            raise PeopleError(422, f"Change 1 to {CHANGE_LIMIT:,} leads at a time.")
        if status is None and campaign is None:
            raise PeopleError(422, "Name a status or a campaign to change.")
        results: dict[str, str] = {}
        async with self.db.pool.acquire() as conn:
            if status is not None:
                if status not in records.LEAD_STATUSES:
                    raise PeopleError(422, "A lead's status is open, handed_over or closed.")
                if status == "closed" and close_reason not in records.CLOSE_REASONS:
                    raise PeopleError(
                        422, f"Say why it's closed: {', '.join(records.CLOSE_REASONS)}."
                    )
                for person_id in person_ids:
                    try:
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
                        results[str(person_id)] = "not in People"
                        continue
                    results[str(person_id)] = (
                        STATUS_WORDS[status].lower() if changed else "unchanged"
                    )
                if status != "open":
                    # Nothing more goes out to a lead someone took over or closed.
                    await campaigns.leave(conn, project.id, person_ids, status)
            if campaign is not None:
                try:
                    if campaign in ("none", ""):
                        await campaigns.leave(conn, project.id, person_ids, "removed_by_member")
                        results.update({str(p): "no campaign" for p in person_ids})
                    else:
                        results.update(
                            await campaigns.enroll(
                                conn,
                                project.id,
                                UUID(str(campaign)),
                                person_ids,
                                by_kind="member",
                                by=viewer,
                                reason=reason,
                            )
                        )
                except ValueError as error:
                    if isinstance(error, campaigns.CampaignError):
                        raise PeopleError(
                            404 if error.code == "not_found" else 409, error.message
                        ) from None
                    raise PeopleError(422, "That isn't a campaign.") from None
        return {"results": results}

    # Campaigns.

    async def campaigns(
        self, project_id: UUID, viewer: str, *, sender: str | None = None, query: str = ""
    ) -> dict[str, Any]:
        project = await self._project(project_id, viewer)
        async with self.db.pool.acquire() as conn:
            listed = await campaigns.listed(conn, project.id)
            counted = {
                c["id"]: campaigns.numbers(await campaigns.people(conn, project.id, c["id"]))
                for c in listed
            }
        members = await self._members(project.id, viewer)
        names = {m["id"]: m["name"] for m in members}
        names.update(await self._names(viewer, {c["sender"] for c in listed} - set(names)))
        words = query.casefold().strip()
        rows = [
            self._campaign_row(c, names, counted[c["id"]])
            for c in listed
            if (not sender or c["sender"] == sender)
            and (not words or words in c["name"].casefold())
        ]
        return {"campaigns": rows, "senders": members}

    def _campaign_row(self, campaign: dict, names: dict[str, str], counts: dict) -> dict[str, Any]:
        return {
            "id": campaign["id"],
            "name": campaign["name"],
            "status": campaign["status"],
            "sender": names.get(campaign["sender"], "A teammate"),
            "sender_id": campaign["sender"],
            "tag": campaign["tag"],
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
            sequence = await campaigns.steps(conn, found)
            degrees = await record_degrees.for_records(
                conn,
                project.id,
                [person["record_id"] for person in people],
                senders={person["record_id"]: found["sender"] for person in people},
            )
            daily = (
                None if found["tag"] else await campaigns.run_of(conn, project.id, found["sender"])
            )
        names = await self._names(
            viewer, {found["sender"]} | {degree["member"] for degree in degrees.values()}
        )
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
                "state": person["state"],
                "state_at": person["state_at"],
                "in_it": person["ended_at"] is None,
                "status": person["lead_status"],
                "close_reason": person["close_reason"],
                "reply": person["reply_body"],
                "replied_at": person["replied_at"],
                "thread_url": person["reply_url"],
            }
            for person in people
        ]
        return {
            **self._campaign_row(found, names, campaigns.numbers(people)),
            "steps": sequence,
            "personalize": bool(found["personalize"]),
            # The saved workflow that sends this campaign's steps each day, if there is one.
            "daily_run": (
                {
                    "status": daily["status"],
                    "scheduled": daily["scheduled"],
                    "next_run_at": daily["next_run_at"],
                }
                if daily
                else None
            ),
            "variables": list(campaigns.VARIABLES),
            "leads": rows[: campaigns.PEOPLE_PAGE * 10],
            "replies": [row for row in rows if row["replied_at"]],
        }

    async def create_campaign(
        self, project_id: UUID, viewer: str, *, name: Any, sender: Any, steps: Any = None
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
    ) -> dict[str, Any] | None:
        """Rename, pause, resume or archive (the screen's Delete), or say whether Tin adapts
        each message to the person. Archived answers None."""

        project = await self._project(project_id, viewer)
        try:
            async with self.db.pool.acquire() as conn, conn.transaction():
                if await campaigns.get(conn, project.id, campaign_id) is None:
                    raise PeopleError(404, "This campaign is no longer here.")
                if name is not None:
                    await campaigns.rename(conn, project.id, campaign_id, name)
                if personalize is not None:
                    await campaigns.set_personalize(conn, project.id, campaign_id, personalize)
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


def _planned(
    enrolled: dict[str, Any], saved: list[dict[str, Any]], now: datetime
) -> dict[str, datetime]:
    """When the lead's next message is planned, and the one after it, as the pane's steps:
    the days `campaigns.next_step` would wait, from what already went. An overdue message
    reads today: it goes with the sender's next run."""

    dates = campaigns.step_dates(enrolled)
    # Asked from the far past, next_step answers with the day the next message is due.
    due = campaigns.next_step(saved, enrolled, datetime.min.replace(tzinfo=UTC))
    if due["action"] != "wait" or due.get("why") != "delay" or due.get("until") is None:
        return {}
    messages = [step for step in saved if step["kind"] != "connection_request"]
    had = len(enrolled.get("message_times") or [])
    at = max(due["until"], now)
    planned: dict[str, datetime] = {}
    if dates["sent"] is None:
        planned["sent"] = at
        if had + 1 < len(messages):
            planned["followed_up"] = at + timedelta(days=messages[had + 1]["delay_days"] or 0)
    elif dates["followed_up"] is None:
        planned["followed_up"] = at
    return planned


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
