"""A daily blog post Tin merged is queued for Google's Request indexing (blog_indexing.py)."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from disposable_db import migrated_database

from tin_lite import blog_indexing
from tin_lite.blog_indexing import post_url
from tin_lite.search_indexing import SearchIndexing, SearchIndexingError

PROPS = ["sc-domain:acme.com"]
FILES = [
    {"path": "src/content/blog/kubernetes-cost-spike.mdx", "content": "..."},
    {"path": "public/blog/kubernetes-cost-spike/header.png", "content": "", "encoding": "base64"},
]


def test_the_post_address_is_the_first_link_inside_a_property_that_names_a_post_file():
    body = (
        "Post: https://www.acme.com/blog/kubernetes-cost-spike.\n\n"
        "Covers the spike; see https://news.ycombinator.com/item?id=1 for the thread."
    )
    assert post_url(body, FILES, PROPS) == "https://www.acme.com/blog/kubernetes-cost-spike"
    # A source link outside the property comes first; the post's own address still wins.
    body = "Source: https://other.io/kubernetes-cost-spike\nPost: https://acme.com/blog/kubernetes-cost-spike"
    assert post_url(body, FILES, PROPS) == "https://acme.com/blog/kubernetes-cost-spike"


def test_an_address_tin_cannot_vouch_for_is_left_alone():
    # Outside every property.
    assert post_url("Post: https://other.io/blog/kubernetes-cost-spike", FILES, PROPS) is None
    # Inside the property, but no file of the pull request has that name.
    assert post_url("Post: https://acme.com/pricing-and-plans", FILES, PROPS) is None
    # A bare section is not the post.
    assert post_url("Post: https://acme.com/blog", FILES, PROPS) is None
    # No link, or plain http.
    assert post_url("A post about costs.", FILES, PROPS) is None
    assert post_url("Post: http://acme.com/blog/kubernetes-cost-spike", FILES, PROPS) is None
    assert post_url("", [], PROPS) is None


@pytest.fixture
async def db():
    async with migrated_database(max_size=5) as database:
        yield database


async def test_a_merged_post_waits_for_the_deploy_then_goes_to_the_worker(db):
    project = await db.create_project(name="Acme", state_repo_id=f"repo-{uuid4().hex[:8]}")
    run = SimpleNamespace(id=uuid4(), project_id=project.id)
    manifest = {"body": "Post: https://acme.com/blog/kubernetes-cost-spike", "files": FILES}

    assert await blog_indexing.request_after_merge(db.pool, run=run, manifest=manifest) == {
        "outcome": "no_property"
    }
    service = SearchIndexing(db.pool)
    await service.set_property(project.id, PROPS[0])
    assert await blog_indexing.request_after_merge(
        db.pool, run=run, manifest={"body": "No address", "files": FILES}
    ) == {"outcome": "no_address"}
    # A manifest that could not be read never fails the merge.
    assert (await blog_indexing.request_after_merge(db.pool, run=run, manifest={}))[
        "outcome"
    ] == "no_address"

    queued = await blog_indexing.request_after_merge(db.pool, run=run, manifest=manifest)
    assert queued == {
        "outcome": "queued",
        "url": "https://acme.com/blog/kubernetes-cost-spike",
        "state": "waiting",
    }
    [view] = await service.recent(project.id, [queued["url"]])
    assert view["asked_by"] == "blog"
    # Held for the site's deploy: the worker gets nothing yet.
    assert await service.claim(signed_in=True, account=None) is None
    waits = await db.pool.fetchval(
        "SELECT not_before - created_at FROM search_indexing_requests WHERE project_id = $1",
        project.id,
    )
    assert waits >= blog_indexing.DEPLOY_WAIT


async def test_only_known_sources_may_ask(db):
    project = await db.create_project(name="Acme", state_repo_id=f"repo-{uuid4().hex[:8]}")
    service = SearchIndexing(db.pool)
    await service.set_property(project.id, PROPS[0])
    with pytest.raises(SearchIndexingError):
        await service.request(
            project.id, ["https://acme.com/a"], requested_by="x", source="website"
        )
