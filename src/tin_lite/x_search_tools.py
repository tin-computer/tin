"""Public X search for a procedure, through Tin's own X account's web session.

A procedure that declares `x_search` gets one run-tool grant for it (provider `tin.x`), and
the `search_x` tool on the run's `tin-run` server. The search is made by the reader account in
x_web.py, the same session that reads the clients' X Lists for daily intelligence, so a client
that never connected X can still read what its market says there. The client project's own X
connection is never used and nothing is written to X. The reads cost nothing per post; they are
counted on the run, not charged to it.

The per-run count is a runaway guard set far above a real post's research.

The reader account owns every client's private X List and follows what Tin follows, so a query
whose results depend on the searcher (`list:`, `filter:follows` and the like) is refused: a
procedure for one client must never read another client's List through the search.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any
from uuid import UUID

from tin_lite import x_web

X_SEARCH_PROVIDER = "tin.x"
X_SEARCH_CAPABILITY = "x.search"
MAX_QUERY = 512


class Refused(Exception):
    """A refusal the agent can act on, in one sentence."""


LIMIT_PREFIX = "x.search.limit."
# Search operators whose results depend on the searching account: its Lists, its follows, its
# network. Checked fail closed on the cleaned query, which is also the query sent: any `list:`
# is refused wherever it stands, even inside a word, and a `filter:` only passes for the public
# values below.
OPERATOR = re.compile(r"(?i)(lists?|filter)\s*:\s*([a-z_]*)")
# Characters a query may not hold at all (refused, not stripped, so nothing has to mirror how X
# normalizes): unassigned, private, surrogate, format and enclosing marks by category, control
# characters other than whitespace, and the remaining default-ignorable code points.
REFUSED_CATEGORIES = frozenset({"Cn", "Co", "Cs", "Cf", "Me"})
IGNORABLE = re.compile(
    "[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u3164\ufe00-\ufe0f\uffa0\U000e0100-\U000e01ef]"
)
PUBLIC_FILTERS = frozenset(
    {
        "links",
        "media",
        "images",
        "videos",
        "native_video",
        "twimg",
        "replies",
        "self_threads",
        "quote",
        "retweets",
        "nativeretweets",
        "hashtags",
        "mentions",
        "news",
        "safe",
        "spaces",
        "verified",
        "blue_verified",
    }
)


def clean(query: str) -> str | None:
    """The query as checked and as sent (NFKC, trimmed), or None when it holds a character
    X might drop or read differently."""
    text = unicodedata.normalize("NFKC", query).strip()
    for char in text:
        category = unicodedata.category(char)
        if (
            category in REFUSED_CATEGORIES
            or (category == "Cc" and not char.isspace())
            or IGNORABLE.match(char)
        ):
            return None
    return text


def _account_operator(text: str) -> bool:
    return any(
        name.lower() != "filter" or value.lower() not in PUBLIC_FILTERS
        for name, value in OPERATOR.findall(text)
    )


def capabilities(limit: int) -> tuple[str, ...]:
    """The grant's capabilities: the search itself, and the run's pinned count beside it."""
    return (X_SEARCH_CAPABILITY, f"{LIMIT_PREFIX}{limit}")


def _limit(grant) -> int:
    for capability in grant.capabilities:
        if capability.startswith(LIMIT_PREFIX) and capability[len(LIMIT_PREFIX) :].isdigit():
            return int(capability[len(LIMIT_PREFIX) :])
    return 0


async def _count(database, run_id: UUID, limit: int) -> None:
    count = await database.pool.fetchval(
        """INSERT INTO effect_receipts (execution_key, operation, status, result)
           VALUES ($1, 'x.search', 'started', '{"n": 1}'::jsonb)
           ON CONFLICT (execution_key) DO UPDATE SET
               result = jsonb_build_object(
                   'n', COALESCE((effect_receipts.result->>'n')::int, 0) + 1),
               updated_at = now()
           RETURNING (result->>'n')::int""",
        f"x-search:{run_id}:searches",
    )
    if count > limit:
        raise Refused(
            f"this run has made {limit} X searches, Tin's limit for one run; use the web for "
            "the rest"
        )


async def search(runtime, settings, *, token: str, query: Any, max_results: Any) -> dict[str, Any]:
    """One page of public posts from about the last seven days that match an X search query."""
    database = runtime.database
    grant = await database.authorize_run_tool_grant(token=token, capability=X_SEARCH_CAPABILITY)
    # intel.sources_seed carries X search on its own grant (intel_sources_tools).
    if grant is None or grant.provider_key not in {X_SEARCH_PROVIDER, "tin.intel_sources"}:
        raise Refused("this run has no X search; use the web instead")
    web = x_web.reader(settings)
    if web is None:
        raise Refused("X search is not set up here; use the web instead")
    if not isinstance(query, str) or len(query) > MAX_QUERY or not query.strip():
        raise Refused(f"query must be 1 to {MAX_QUERY} characters of X search syntax")
    query = clean(query)
    if query is None:
        raise Refused("the query holds invisible or unassigned characters; use plain text")
    if _account_operator(query):
        raise Refused(
            "list: isn't allowed, and filter: only for public filters (links, media, images, "
            "videos, replies, quote, retweets, verified and the like); search public posts"
        )
    if isinstance(max_results, bool) or not isinstance(max_results, int):
        raise Refused("max_results must be a whole number from 10 to 100")
    max_results = min(max(max_results, 10), 100)
    limit = _limit(grant)
    if not limit:
        raise Refused("this run has no X search; use the web instead")
    await _count(database, grant.run_id, limit)
    try:
        page = await web.search(query, max_results)
    except x_web.XWebError as exc:
        if exc.kind == "refused":
            # X's answer to this query (bad syntax, nothing it will show) the agent can act on.
            raise Refused(f"X refused the search: {str(exc)[:300]}") from None
        raise Refused("X search is unavailable right now; use the web instead") from None
    return {"query": query, "posts": page["posts"]}
