"""A customer is a company: marking one person covers everyone there, now and later.

A member marks a person a customer (People, Leads or MCP). The mark keeps, in its `detail`, the
company they were at then: its name and their work email's domain. Everyone else at that company
reads as a customer too, written by code (WRITER), so campaigns, connection requests and every
count that leaves customers out leaves them out with no check of its own. The company is the one
kept with the mark: a customer who changes jobs doesn't make the new employer one.

- `mark` is a member's yes or no. A yes covers the company's people already in People; a no
  about the person who was marked lets go of them, unless a member marked someone else there.
- `follow` runs whenever someone gets a company or an email (people_records), so a colleague who
  signs up next month is a customer from their first visit. It also lets go of someone who moved.
- What a member says about one person stands: a "no" keeps that person a lead.

A covered lead who was open closes as `customer`; one a member already took over or closed keeps
their status. Someone's company is matched by email domain, or by name as intent matches
colleagues (`people_intent.company_key`): "Quanta", "Quanta Ltd" and ana@quanta.vc are one
company. Two different domains are two companies unless a name joins them. Personal addresses say
nothing.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from tin_lite import people_records as records
from tin_lite.people_intent import company_key

WRITER = "people.customers"


@dataclass(frozen=True)
class Company:
    """What names a company: matching keys of its name, and email domains."""

    names: frozenset[str] = frozenset()
    domains: frozenset[str] = frozenset()
    label: str = ""

    def __bool__(self) -> bool:
        return bool(self.names or self.domains)

    def same(self, other: Company) -> bool:
        return bool(
            self.names & other.names
            or self.domains & other.domains
            or self.names & {company_key(domain) for domain in other.domains}
            or other.names & {company_key(domain) for domain in self.domains}
        )


def company_of(name: str | None, emails: list[str] | None) -> Company:
    """The company a person's `company` value and work emails name."""

    label = " ".join((name or "").split())
    domains = {domain for email in emails or () if (domain := records.company_from_email(email))}
    names = set()
    # A company Tin read from an email address is that domain, not a name.
    if as_domain := records.company_from_email(f"x@{label}") if _is_domain(label) else None:
        domains.add(as_domain)
    elif key := company_key(label):
        names.add(key)
    return Company(
        frozenset(names), frozenset(domains), label if names else min(domains, default="")
    )


def _is_domain(text: str) -> bool:
    return bool(records.EMAIL.fullmatch(f"x@{text.casefold()}"))


def _kept(detail: Any) -> Company | None:
    detail = json.loads(detail) if isinstance(detail, str) else detail
    if not isinstance(detail, dict) or not ("names" in detail or "domains" in detail):
        return None
    return Company(
        frozenset(detail.get("names") or ()),
        frozenset(detail.get("domains") or ()),
        str(detail.get("company") or ""),
    )


_PERSON = """
    SELECT r.id, company.value_text AS company,
        customer.value_text AS customer, customer.set_by_kind, customer.set_by, customer.detail,
        (SELECT array_agg(i.value) FROM record_identifiers i
         WHERE i.record_id = r.id AND i.kind = 'email') AS emails
    FROM records r
    LEFT JOIN record_values company ON company.record_id = r.id AND company.field = 'company'
    LEFT JOIN record_values customer ON customer.record_id = r.id AND customer.field = 'customer'
    WHERE r.project_id = $1 AND r.merged_into IS NULL"""


async def companies(conn, project_id: UUID) -> list[Company]:
    """The companies members marked someone at. A mark from before it kept its company reads as
    the person's current one."""

    rows = await conn.fetch(
        _PERSON  # noqa: S608 - constant SQL
        + """ AND r.id IN (SELECT record_id FROM record_values WHERE project_id = $1
                           AND field = 'customer' AND value_text = 'yes'
                           AND set_by_kind = 'member')""",
        project_id,
    )
    found = [_kept(row["detail"]) or company_of(row["company"], row["emails"]) for row in rows]
    return [company for company in found if company]


async def mark(
    conn, project_id: UUID, person_ids: list[UUID], customer: bool, *, member: str
) -> dict[str, Any]:
    """A member's yes or no about these people, and what it means for their companies. Returns
    `marked`, `gone` (no longer in People) and `covered`: how many others now count as
    customers because of it."""

    marked: list[UUID] = []
    gone: list[UUID] = []
    async with conn.transaction():
        for person_id in person_ids:
            row = await conn.fetchrow(
                _PERSON + " AND r.id = $2",  # noqa: S608 - constant SQL
                project_id,
                await records.current(conn, project_id, person_id),
            )
            if row is None:
                gone.append(person_id)
                continue
            detail = None
            if customer and (company := company_of(row["company"], row["emails"])):
                detail = {
                    "company": company.label,
                    "names": sorted(company.names),
                    "domains": sorted(company.domains),
                }
            if (row["customer"], row["set_by_kind"], customer) == ("yes", "member", True):
                # Marked before: the company it was marked at stays.
                detail = json.loads(row["detail"]) if row["detail"] else detail
            await records.set_by_member(
                conn,
                project_id,
                row["id"],
                [records.Value("customer", "yes" if customer else "no", detail=detail)],
                member=member,
            )
            marked.append(person_id)
            if customer:
                await _stop(conn, project_id, row["id"], "removed_by_member")
        covered = await cover(conn, project_id) if marked else 0
    return {"marked": marked, "gone": gone, "covered": covered}


async def cover(conn, project_id: UUID) -> int:
    """Everyone in the project against the customers' companies; how many became customers."""

    wanted = await companies(conn, project_id)
    covered = 0
    for row in await conn.fetch(
        _PERSON  # noqa: S608 - constant SQL
        + """ AND customer.set_by_kind IS DISTINCT FROM 'member'
              AND ($2 OR customer.value_text IS NOT NULL)""",
        project_id,
        bool(wanted),
    ):
        covered += await _apply(conn, project_id, row, wanted)
    return covered


async def follow(conn, project_id: UUID, record_id: UUID) -> None:
    """Someone's company or email changed: a customer now, or no longer one."""

    row = await conn.fetchrow(
        _PERSON + " AND r.id = $2",  # noqa: S608 - constant SQL
        project_id,
        record_id,
    )
    if row is None or row["set_by_kind"] == "member":
        return
    await _apply(conn, project_id, row, await companies(conn, project_id))


async def _apply(conn, project_id: UUID, row, wanted: list[Company]) -> bool:
    """Write or take back what one person's company says; True when it made them a customer."""

    own = company_of(row["company"], row["emails"])
    company = next((company for company in wanted if own and company.same(own)), None)
    if company is not None and row["customer"] != "yes":
        await records.set_values(
            conn,
            project_id,
            row["id"],
            [records.Value("customer", "yes", f"{company.label} is a customer")],
            set_by_kind="run",
            set_by=WRITER,
        )
        await _stop(conn, project_id, row["id"], "closed")
        return True
    if company is None and row["customer"] == "yes" and row["set_by"] == WRITER:
        await records.clear_customer(conn, project_id, row["id"], set_by=WRITER)
    return False


async def _stop(conn, project_id: UUID, record_id: UUID, reason: str) -> None:
    """A customer isn't asked to connect, even if a request already waits, and is in no
    campaign."""

    from tin_lite import campaigns, linkedin_requests

    await linkedin_requests.drop_customer(conn, project_id, record_id)
    await campaigns.leave(conn, project_id, [record_id], reason)
