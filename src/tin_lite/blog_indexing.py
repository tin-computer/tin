"""Asking Google to index a daily blog post once Tin merged it.

`content.blog_post` writes a post from the day's news; with `delivery: main` Tin merges it
itself (blog_publish). A news post is worth most in its first days, so Tin then queues the
post's address for Search Console's Request indexing (search_indexing), held back long enough
for the site to deploy it.

The address comes from the pull request's description, where the agent writes it on a line of
its own (`Post: https://...`). Tin takes it only when it sits inside a Search Console property
an operator opened to the project and its last path segment names a file of the post, so the
agent's words can't spend the property's daily requests on some other page. A post a person
merges later isn't seen here, and nothing about indexing ever fails the run: the post is
already published.
"""

from __future__ import annotations

import logging
import re
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit

from tin_lite.search_indexing import (
    SearchIndexing,
    SearchIndexingError,
    normalize_url,
    property_for,
)

# Long enough for a static site or a Vercel build to put the merged post live.
DEPLOY_WAIT = timedelta(minutes=10)
_LINK = re.compile(r"https://[^\s<>()\[\]\"'`]+")

log = logging.getLogger(__name__)


def post_url(body: str, files: list[dict[str, Any]], properties: list[str]) -> str | None:
    """The post's public address as the description gives it, when Tin can vouch for it."""
    paths = [str(item.get("path") or "").lower() for item in files if isinstance(item, dict)]
    for found in _LINK.findall(body or ""):
        try:
            url = normalize_url(found.rstrip(".,;:!?"))
        except SearchIndexingError:
            continue
        if property_for(url, properties) is None:
            continue
        segments = [part for part in urlsplit(url).path.lower().split("/") if part]
        slug = segments[-1] if segments else ""
        # The page's own name, not a bare section such as /blog.
        if len(slug) >= 8 and any(slug in path for path in paths):
            return url
    return None


async def request_after_merge(pool, *, run, manifest: dict[str, Any]) -> dict[str, Any]:
    """Queue the merged post for indexing. Returns what happened; never raises."""
    try:
        indexing = SearchIndexing(pool)
        properties = await indexing.properties(run.project_id)
        if not properties:
            return {"outcome": "no_property"}
        url = post_url(str(manifest.get("body") or ""), manifest.get("files") or [], properties)
        if url is None:
            return {"outcome": "no_address"}
        [receipt] = await indexing.request(
            run.project_id,
            [url],
            requested_by=f"content.blog_post run {run.id}",
            source="blog",
            delay=DEPLOY_WAIT,
        )
        return {"outcome": "queued", "url": url, "state": receipt.get("state")}
    except Exception as exc:  # noqa: BLE001 - the post is live either way
        log.warning("The blog post was not queued for indexing: %s", type(exc).__name__)
        return {"outcome": "error"}
