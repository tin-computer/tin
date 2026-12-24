"""One person, two records: someone known by a work email who is also in Leads by LinkedIn.

Site users arrive with an email and often no name, while the same person already sits in Leads as
a connection or a profile viewer. No read names both, so `upsert_person` never merges them.
`match` does, only when the email fits exactly one person:

- their full name matches: the name the product gave, or the one the address spells out
  (deniz.caliskan@, anasouza@). A first name alone never does: a company can have four people
  of one name;
- the address's domain names the LinkedIn person's company ("getfielding.com" is Fielding). A
  personal address names no company, so it never matches;
- they signed in with it, or a member added it. An address only typed into a form could be
  anyone's;
- one LinkedIn person fits, and Tin doesn't know another address for them at that domain.

The LinkedIn record survives, with its name, company and fit, and gets the visits. A merge can't
be undone, so anyone less certain stays as they are, listed by their email.
"""

from __future__ import annotations

import re
import unicodedata
from uuid import UUID

from tin_lite import people_records as records
from tin_lite.people_intent import company_key

# Letters Unicode doesn't take apart into a plain letter and its mark.
_PLAIN = str.maketrans({"ı": "i", "İ": "i", "ø": "o", "ł": "l", "ß": "ss", "đ": "d", "æ": "ae"})
# What a company adds to its name to get a domain: "getfielding", "acmehq".
_ADDED = re.compile(r"^(?:get|try|use|join|hey)(?=.{4})|(?<=.{4})(?:app|hq|ai|labs?)$")
# What a company's full name says beyond the one it goes by: "Kestrel Ventures" is kestrel.vc.
_DESCRIBES = frozenset(
    """ai app capital consulting global international lab labs partners search software solutions
    studio studios systems talent tech technologies technology vc ventures""".split()
)


def _tokens(name: str | None) -> list[str]:
    folded = unicodedata.normalize("NFKD", (name or "").translate(_PLAIN).lower())
    return re.findall(r"[a-z]+", "".join(c for c in folded if not unicodedata.combining(c)))


def full_name(name: str | None) -> tuple[str, str] | None:
    """First and last name for matching; None without both ("Ana", "Ana S.")."""

    words = _tokens(name)
    if len(words) < 2 or len(words[0]) < 2 or len(words[-1]) < 2:
        return None
    return words[0], words[-1]


def spelled(email: str) -> str:
    """An address's name part, letters only: "Deniz.Caliskan+x@" is "denizcaliskan"."""

    return "".join(_tokens(email.split("@", 1)[0].split("+", 1)[0]))


def at_company(domain: str, company: str | None) -> bool:
    """Whether the domain names this company. Beyond what matches colleagues, since a full name
    agrees too: "getfielding.com" is Fielding AI, "kestrel.vc" is Kestrel Ventures. Never a
    name that only starts the same: anyone can register "kestrel-mail.com"."""

    ours, theirs = company_key(domain), company_key(company)
    if not ours or not theirs:
        return False
    words = (company or "").split()
    while len(words) > 1 and words[-1].strip(".,()").casefold() in _DESCRIBES:
        words.pop()
    return bool({ours, _ADDED.sub("", ours)} & {theirs, company_key(" ".join(words))})


async def match(conn, project_id: UUID) -> int:
    """Merge the project's email-only people into the LinkedIn person each one is; how many."""

    rows = await conn.fetch(
        """SELECT r.id, name.value_text AS name, company.value_text AS company,
               array_agg(i.value) FILTER (WHERE i.kind = 'email') AS emails,
               bool_or(i.kind <> 'email') AS linkedin,
               EXISTS (SELECT 1 FROM record_values tier WHERE tier.record_id = r.id
                       AND tier.field = 'web_tier' AND tier.value_text = 'lead') AS typed
           FROM records r
           JOIN record_identifiers i ON i.record_id = r.id
           LEFT JOIN record_values name ON name.record_id = r.id AND name.field = 'name'
           LEFT JOIN record_values company
               ON company.record_id = r.id AND company.field = 'company'
           WHERE r.project_id = $1 AND r.merged_into IS NULL AND r.type = 'person'
           GROUP BY r.id, name.value_text, company.value_text
           ORDER BY r.created_at, r.id""",
        project_id,
    )
    by_name: dict[tuple[str, str], list] = {}
    by_spelling: dict[str, list] = {}
    taken: dict[UUID, set[str]] = {}
    for row in rows:
        if not row["linkedin"] or not (name := full_name(row["name"])):
            continue
        taken[row["id"]] = {email.rsplit("@", 1)[-1] for email in row["emails"] or ()}
        by_name.setdefault(name, []).append(row)
        for spelling in {name[0] + name[1], name[1] + name[0], "".join(_tokens(row["name"]))}:
            by_spelling.setdefault(spelling, []).append(row)
    merged = 0
    for row in rows:
        if row["linkedin"] or row["typed"]:
            continue
        name = full_name(row["name"])
        fits: dict[UUID, str] = {}
        for email in row["emails"]:
            if not (domain := records.company_from_email(email)):
                continue
            named = by_name.get(name, []) if name else by_spelling.get(spelled(email), [])
            for person in named:
                if at_company(domain, person["company"]):
                    fits[person["id"]] = domain
        if len(fits) != 1:
            continue
        [(person_id, domain)] = fits.items()
        if domain in taken[person_id]:
            continue
        if await records.merge(conn, project_id, person_id, row["id"]):
            taken[person_id].add(domain)
            merged += 1
    return merged
