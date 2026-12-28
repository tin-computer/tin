"""CRM lists into People, by universe: the CRM-neutral part of `people.crm_sync`.

A project's `crm/universes.yaml` names the CRM lists Tin may read and, for each, which entry field
says a person's segment and which segments make up each universe (the groups the client sells to
differently). Tin keeps People in step with those lists: everyone selected is added or matched
(LinkedIn profile, then email) with managed tags, and a re-sync takes managed tags off people
who moved universe or left a list. The CRM stays in charge, and Tin never deletes or forgets a
person. A list the file does not name is never read. When the file also names a `handover` list,
Tin adds its leads to that list (crm_handover.py); it changes nothing else in the CRM.

Managed tags, by prefix: `universe: `, `tier `, `signal: `, `from: attio/`, `account: `. A
member's own tags are never touched.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import yaml

from tin_lite import people_records as records
from tin_lite.domain import CRM_SYNC_WORKFLOW_NAME
from tin_lite.workflow_inputs import WorkflowInputError

KEY = CRM_SYNC_WORKFLOW_NAME
WORKFLOW_ID = UUID("b3f1c2d4-5e6a-4b7c-8d9e-0f1a2b3c4d5e")
INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"project_id": {"type": "string", "format": "uuid"}},
    "required": ["project_id"],
}
PATH = "crm/universes.yaml"
REPORT = "crm/sync.md"
CRMS = frozenset({"attio"})
MANAGED = ("universe: ", "tier ", "signal: ", "from: attio/", "account: ")
MAX_TAG = 60
SLUG = re.compile(r"^[A-Za-z0-9_-]{1,100}$")


@dataclass(frozen=True)
class ListRule:
    list: str
    segment_field: str
    universes: dict[str, str]  # segment -> universe
    tier_prefixes: tuple[str, ...] | None


@dataclass(frozen=True)
class AccountRule:
    list: str
    segment_field: str


@dataclass(frozen=True)
class Mapping:
    crm: str
    lists: tuple[ListRule, ...]
    accounts: tuple[AccountRule, ...]
    # The list Tin adds its leads to; None when the project hands nothing over.
    handover: str | None = None


@dataclass(frozen=True)
class PersonRow:
    crm_id: str | None
    linkedin_url: str | None
    email: str | None
    name: str | None
    headline: str | None
    company: str | None
    company_id: str | None
    segment: str | None
    tier: str | None
    signal: str | None


@dataclass(frozen=True)
class Planned:
    row: PersonRow
    universe: str
    tags: tuple[str, ...]


@dataclass
class Plan:
    people: list[Planned] = field(default_factory=list)
    skipped: Counter = field(default_factory=Counter)
    # Every person in the CRM by LinkedIn profile, and who is on the handover list already.
    crm_people: dict[str, str] = field(default_factory=dict)
    handed: set[str] = field(default_factory=set)


def load_mapping(text: str) -> Mapping:
    """Parse crm/universes.yaml. A problem in it is the founder's input: WorkflowInputError."""

    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError:
        raise WorkflowInputError(f"{PATH} isn't valid YAML") from None
    if not isinstance(data, dict):
        raise WorkflowInputError(f"{PATH} should map `crm`, `lists` and `accounts`")
    crm = data.get("crm")
    if crm not in CRMS:
        raise WorkflowInputError(f"{PATH} names `crm: {crm}`; Tin reads `attio`")
    lists = []
    for entry in data.get("lists") or []:
        name = str((entry or {}).get("list") or "")
        if not SLUG.match(name):
            raise WorkflowInputError(f"{PATH} has a list without a valid `list` slug")
        segment_field = entry.get("segment_field")
        if not isinstance(segment_field, str) or not SLUG.match(segment_field):
            raise WorkflowInputError(f"{PATH}: list {name} has no `segment_field`")
        segments: dict[str, str] = {}
        for universe, values in (entry.get("universes") or {}).items():
            if not isinstance(values, list) or not all(isinstance(x, str) for x in values):
                raise WorkflowInputError(
                    f"{PATH}: list {name}, universe {universe} must list segment names"
                )
            for segment in values:
                if segments.get(segment, universe) != universe:
                    raise WorkflowInputError(
                        f"{PATH}: list {name} maps segment {segment} to two universes"
                    )
                segments[segment] = str(universe)
        prefixes = (entry.get("include") or {}).get("tier_prefix")
        lists.append(
            ListRule(
                name,
                segment_field,
                segments,
                tuple(str(p) for p in prefixes) if prefixes else None,
            )
        )
    accounts = []
    for entry in data.get("accounts") or []:
        name = str((entry or {}).get("list") or "")
        segment_field = (entry or {}).get("segment_field")
        if not SLUG.match(name) or not isinstance(segment_field, str):
            raise WorkflowInputError(f"{PATH} has an account list without `list` or field")
        accounts.append(AccountRule(name, segment_field))
    if not lists:
        raise WorkflowInputError(f"{PATH} maps no lists")
    handover = data.get("handover")
    if handover is not None:
        handover = (handover or {}).get("list") if isinstance(handover, dict) else None
        if not isinstance(handover, str) or not SLUG.match(handover):
            raise WorkflowInputError(f"{PATH}: `handover` needs a valid `list` slug")
        if handover in {rule.list for rule in lists}:
            raise WorkflowInputError(f"{PATH}: `handover` can't be a list Tin also reads from")
    return Mapping(crm, tuple(lists), tuple(accounts), handover)


def company_from_fit(text: str | None) -> str | None:
    """The employer named at the end of a fit note, such as "Too large at Anthropic"."""

    if not text:
        return None
    text = text.strip()
    if text.lower().startswith("at "):
        name = text[3:]
    elif " at " in text:
        name = text.rsplit(" at ", 1)[1]
    else:
        return None
    name = name.strip()
    return None if not name or name.lower() == "unknown" else name


_PROFILE = re.compile(r"^(?:https?://)?(?:[\w-]+\.)?linkedin\.com/in/([^/?#\s]+)", re.I)


def profile_url(url: str | None) -> str | None:
    match = _PROFILE.match((url or "").strip())
    return f"https://www.linkedin.com/in/{match.group(1)}" if match else None


def managed(tag: str) -> bool:
    return tag.startswith(MANAGED)


def _cut(tag: str) -> str:
    return tag[:MAX_TAG].rstrip()


def select(
    rule: ListRule, rows: list[PersonRow], accounts: dict[str, str]
) -> tuple[list[Planned], Counter]:
    kept: list[Planned] = []
    skipped: Counter = Counter()
    for row in rows:
        universe = rule.universes.get(row.segment or "")
        if universe is None:
            skipped["segment not mapped"] += 1
            continue
        tier = (row.tier or "").strip()
        if rule.tier_prefixes is not None and tier[:2] not in rule.tier_prefixes:
            skipped["tier not included"] += 1
            continue
        linkedin = profile_url(row.linkedin_url)
        email = (row.email or "").strip() or None
        if email and not records.EMAIL.fullmatch(email.lower()):
            email = None
        if not linkedin and not email:
            skipped["no LinkedIn profile or email"] += 1
            continue
        tags = [f"universe: {universe}"]
        if tier:
            tags.append(f"tier {tier[:2]}")
        if row.signal:
            tags.append(f"signal: {row.signal}")
        tags.append(f"from: attio/{rule.list}")
        account = accounts.get(row.company_id or "") or accounts.get((row.company or "").lower())
        if account:
            tags.append(f"account: {account}")
        clean = PersonRow(**{**row.__dict__, "linkedin_url": linkedin, "email": email})
        kept.append(Planned(clean, universe, tuple(_cut(t) for t in tags)))
    return kept, skipped


# Attio's record and entry shapes.


def _first(values: dict, name: str) -> dict:
    items = (values or {}).get(name) or []
    return items[0] if items and isinstance(items[0], dict) else {}


def _text(values: dict, name: str, key: str = "value") -> str | None:
    value = _first(values, name).get(key)
    value = value.strip() if isinstance(value, str) else value
    return str(value) if value not in (None, "") else None


def _option(values: dict, name: str) -> str | None:
    # A select or status attribute holds option.title (status.title); a text one holds value.
    first = _first(values, name)
    for key in ("option", "status"):
        title = (first.get(key) or {}).get("title") if isinstance(first.get(key), dict) else None
        if isinstance(title, str):
            return title.strip() or None
    return _text(values, name)


def person_rows(
    entries: list[dict],
    people: dict[str, dict],
    segment_field: str,
    companies: dict[str, dict] | None = None,
) -> list[PersonRow]:
    companies = companies or {}
    rows = []
    for entry in entries:
        pid = entry.get("parent_record_id")
        ev = entry.get("entry_values") or {}
        pv = (people.get(pid) or {}).get("values") or {}
        company_id = _first(pv, "company").get("target_record_id")
        company = None
        if company_id:
            company = _text((companies.get(company_id) or {}).get("values") or {}, "name")
        company = company or company_from_fit(_text(ev, "company_fit"))
        rows.append(
            PersonRow(
                crm_id=pid,
                linkedin_url=_text(pv, "linkedin"),
                email=_text(pv, "email_addresses", "email_address"),
                name=_text(pv, "name", "full_name"),
                headline=_text(pv, "job_title"),
                company=company,
                company_id=company_id,
                segment=_option(ev, segment_field),
                tier=_option(ev, "tier"),
                signal=_option(ev, "intent"),
            )
        )
    return rows


def account_index(
    entries: list[dict], companies: dict[str, dict], segment_field: str
) -> dict[str, str]:
    index: dict[str, str] = {}
    for entry in entries:
        segment = _option(entry.get("entry_values") or {}, segment_field)
        cid = entry.get("parent_record_id")
        if not segment or not cid:
            continue
        index[cid] = segment
        name = _text((companies.get(cid) or {}).get("values") or {}, "name")
        if name:
            index[name.lower()] = segment
    return index


async def plan_attio(mapping: Mapping, client: Any) -> Plan:
    """Read the mapped lists (and nothing else) and choose who goes into which universe. A
    person on two mapped lists keeps the first list's universe."""

    people = await client.records("people")
    companies = await client.records("companies")
    accounts: dict[str, str] = {}
    for rule in mapping.accounts:
        accounts.update(
            account_index(await client.entries(rule.list), companies, rule.segment_field)
        )
    plan = Plan()
    if mapping.handover:
        for record_id, record in people.items():
            link = profile_url(_text(record.get("values") or {}, "linkedin"))
            if link:
                plan.crm_people.setdefault(link.lower(), record_id)
        plan.handed = {
            entry["parent_record_id"]
            for entry in await client.entries(mapping.handover)
            if isinstance(entry.get("parent_record_id"), str)
        }
    seen: set[str] = set()
    for rule in mapping.lists:
        rows = person_rows(await client.entries(rule.list), people, rule.segment_field, companies)
        kept, skipped = select(rule, rows, accounts)
        plan.skipped.update(skipped)
        for item in kept:
            key = item.row.linkedin_url or item.row.email or ""
            if key in seen:
                plan.skipped["already in another mapped list"] += 1
                continue
            seen.add(key)
            plan.people.append(item)
    return plan


def summary(counts: dict[str, Any]) -> str:
    universes = counts.get("universes") or {}
    parts = ", ".join(f"{name} {n:,}" for name, n in sorted(universes.items()))
    line = (
        f"{counts.get('in_people', 0):,} people from Attio in Leads"
        + (f" ({parts})" if parts else "")
        + f": {counts.get('added', 0):,} new, {counts.get('retagged', 0):,} moved or left a list."
    )
    skipped = sum((counts.get("skipped") or {}).values())
    line += f" {skipped:,} entries left out." if skipped else ""
    handover = counts.get("handover")
    if handover:
        line += " " + handover_line(handover)
    return line


def handover_line(handover: dict[str, Any]) -> str:
    if handover.get("off"):
        return f"No leads handed over: {handover['off']}."
    handed = handover.get("handed", 0)
    line = f"{handed:,} {'lead' if handed == 1 else 'leads'} handed over to Attio"
    refused = handover.get("refused", 0)
    return line + (f", {refused:,} Attio didn't accept." if refused else ".")


async def apply(
    conn, project_id: UUID, member: str, plan: Plan, *, heartbeat=None
) -> dict[str, Any]:
    """Write the plan into People and take stale managed tags off. Returns counts only."""

    await records.ensure_fields(conn, project_id)
    counts: dict[str, Any] = {"added": 0, "matched": 0, "forgotten": 0, "retagged": 0}
    skipped = Counter(plan.skipped)
    wanted: dict[UUID, set[str]] = {}
    universes: Counter = Counter()
    for index, item in enumerate(plan.people):
        row = item.row
        person = {
            "linkedin_url": row.linkedin_url,
            "email": row.email,
            "name": row.name,
            "headline": row.headline,
            "company": row.company,
        }
        try:
            found = await records.add_person(
                conn,
                project_id,
                member,
                {k: v for k, v in person.items() if v},
                tags=list(item.tags),
            )
        except records.RecordError:
            skipped["Tin couldn't keep this person"] += 1
            continue
        if found["forgotten"]:
            counts["forgotten"] += 1
            continue
        counts["added" if found["new"] else "matched"] += 1
        wanted.setdefault(found["id"], set()).update(item.tags)
        universes[item.universe] += 1
        if heartbeat and index % 200 == 0:
            heartbeat({"written": index})
    # Everyone Tin manages from Attio: whoever carries a `from: attio/` tag, and who's wanted now.
    rows = await conn.fetch(
        """SELECT t.record_id, array_agg(t.tag) AS tags
           FROM record_tags t JOIN records r ON r.id = t.record_id
           WHERE t.project_id = $1 AND r.merged_into IS NULL
             AND t.record_id IN (SELECT record_id FROM record_tags
                                 WHERE project_id = $1 AND tag LIKE 'from: attio/%')
           GROUP BY t.record_id""",
        project_id,
    )
    for row in rows:
        stale = [t for t in row["tags"] if managed(t) and t not in wanted.get(row["record_id"], ())]
        if stale:
            await records.remove_tags(conn, project_id, [row["record_id"]], stale)
            counts["retagged"] += 1
    counts["in_people"] = len(wanted)
    counts["universes"] = dict(universes)
    counts["skipped"] = dict(skipped)
    return counts


def report(counts: dict[str, Any], *, run_id: UUID) -> str:
    """The run's counts as a short Markdown file: no names or other details of people.

    The run and when it synced are part of the file, so a sync that changed nothing still
    writes a new version (code.storage refuses a commit with no changes), and a retried
    publication writes the same bytes.
    """

    synced = f"Run `{run_id}`"
    if counts.get("synced_at"):
        synced = f"Synced {counts['synced_at'][:16].replace('T', ' ')} UTC, run `{run_id}`"

    lines = [
        "# Attio lists in Leads",
        "",
        summary(counts),
        "",
        synced + ".",
        "",
        "| Universe | People |",
        "| --- | --- |",
    ]
    for name, n in sorted((counts.get("universes") or {}).items()):
        lines.append(f"| {name} | {n:,} |")
    skipped = counts.get("skipped") or {}
    if skipped:
        lines += ["", "Left out:", ""]
        lines += [f"- {reason}: {n:,}" for reason, n in sorted(skipped.items())]
    if counts.get("handover"):
        lines += ["", "## Leads handed over", "", handover_line(counts["handover"])]
    return "\n".join(lines) + "\n"
