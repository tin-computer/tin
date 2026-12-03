"""Asking Google to index a page: the operator gate, the queue and its receipts, and the
worker's endpoints (search_indexing.py)."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
from disposable_db import migrated_database
from fastapi import FastAPI
from pydantic import SecretStr

from tin_lite import search_indexing_api
from tin_lite.search_indexing import (
    SearchIndexing,
    SearchIndexingError,
    next_pacific_midnight,
    normalize_property,
    normalize_url,
    property_for,
)

TOKEN = "w" * 40


def test_properties_and_urls_normalize():
    assert normalize_property(" SC-Domain:Example.com ") == "sc-domain:example.com"
    assert normalize_property("https://WWW.example.com") == "https://www.example.com/"
    assert normalize_property("https://example.com/blog") == "https://example.com/blog/"
    for bad in ("example.com", "sc-domain:", "sc-domain:localhost", "ftp://example.com/"):
        with pytest.raises(SearchIndexingError):
            normalize_property(bad)
    assert normalize_url("https://Example.com/a?b=1#top") == "https://example.com/a?b=1"
    assert normalize_url("https://example.com") == "https://example.com/"
    for bad in ("example.com/a", "https://user:pw@example.com/", "javascript:alert(1)", 3):
        with pytest.raises(SearchIndexingError):
            normalize_url(bad)


def test_a_url_belongs_to_the_longest_prefix_or_a_parent_domain():
    props = ["sc-domain:example.com", "https://www.example.com/blog/"]
    assert property_for("https://www.example.com/blog/post", props) == props[1]
    assert property_for("https://www.example.com/blog", props) == props[1]
    assert property_for("https://docs.example.com/x", props) == props[0]
    assert property_for("https://example.com/", props) == props[0]
    assert property_for("https://notexample.com/", props) is None
    assert property_for("https://example.com.evil.io/", props) is None
    assert (
        property_for("https://www.example.com/blogger", ["https://www.example.com/blog/"]) is None
    )


def test_quota_waits_until_just_after_midnight_pacific():
    # 2026-12-03 20:00 UTC is 12:00 in Los Angeles; the next reset is 08:00 UTC on the 4th.
    resume = next_pacific_midnight(datetime(2026, 12, 3, 20, 0, tzinfo=UTC))
    assert resume == datetime(2026, 12, 4, 8, 5, tzinfo=UTC)


@pytest.fixture
async def db():
    async with migrated_database(max_size=5) as database:
        yield database


async def _project(db, name="Acme"):
    return await db.create_project(name=name, state_repo_id=f"repo-{uuid4().hex[:8]}")


async def test_nothing_is_queued_until_an_operator_opens_a_property(db):
    project = await _project(db)
    service = SearchIndexing(db.pool)
    with pytest.raises(SearchIndexingError, match="operator"):
        await service.request(
            project.id, ["https://acme.com/"], requested_by="user_1", source="mcp"
        )
    await service.set_property(project.id, "sc-domain:acme.com")
    rows = await service.request(
        project.id,
        ["https://acme.com/new", "https://other.com/x", "https://acme.com/new#again"],
        requested_by="user_1",
        source="mcp",
    )
    assert [row["state"] for row in rows] == ["waiting", "outside_properties"]
    assert rows[0]["property"] == "sc-domain:acme.com"
    # Asking again while it waits returns the same receipt.
    again = await service.request(
        project.id, ["https://acme.com/new"], requested_by="user_2", source="mcp"
    )
    assert again[0]["request_id"] == rows[0]["request_id"] and again[0]["repeat"]
    with pytest.raises(SearchIndexingError, match="at most"):
        await service.request(
            project.id,
            [f"https://acme.com/{i}" for i in range(21)],
            requested_by="user_1",
            source="mcp",
        )


async def test_a_worker_without_its_sign_in_gets_nothing_and_rows_keep_waiting(db):
    project = await _project(db)
    service = SearchIndexing(db.pool)
    await service.set_property(project.id, "sc-domain:acme.com")
    await service.request(project.id, ["https://acme.com/a"], requested_by="u", source="cli")
    assert (await service.worker_status())["state"] == "never_seen"
    assert await service.claim(signed_in=False, account=None) is None
    assert (await service.worker_status())["state"] == "sign_in_needed"
    job = await service.claim(signed_in=True, account="ops@example.com")
    assert job is not None and job["url"] == "https://acme.com/a"
    assert (await service.worker_status())["state"] == "ready"
    # Claimed rows aren't handed out twice while their lease holds.
    assert await service.claim(signed_in=True, account=None) is None
    assert await service.finish(
        UUID(job["id"]),
        outcome="requested",
        verdict="URL is not on Google",
        detail=None,
    )
    [view] = await service.recent(project.id, ["https://acme.com/a"])
    assert view["state"] == "requested" and view["google_says"] == "URL is not on Google"
    # Requested within the day: a second ask returns the receipt rather than a new request.
    [again] = await service.request(
        project.id, ["https://acme.com/a"], requested_by="u", source="mcp"
    )
    assert again["repeat"] and again["state"] == "requested"
    # A row given back without an answer waits again, and the try doesn't count.
    await service.request(project.id, ["https://acme.com/b"], requested_by="u", source="cli")
    job_b = await service.claim(signed_in=True, account=None)
    assert await service.release(UUID(job_b["id"]))
    assert not await service.release(UUID(job_b["id"]))
    assert (await service.claim(signed_in=True, account=None))["id"] == job_b["id"]
    # A finish for a row that isn't claimed changes nothing.
    assert not await service.finish(UUID(job["id"]), outcome="failed", verdict=None, detail="late")


async def test_a_full_quota_holds_every_waiting_row_of_the_property(db):
    project = await _project(db)
    service = SearchIndexing(db.pool)
    await service.set_property(project.id, "sc-domain:acme.com")
    await service.set_property(project.id, "sc-domain:beta.io")
    await service.request(
        project.id,
        ["https://acme.com/1", "https://acme.com/2", "https://beta.io/1"],
        requested_by="u",
        source="mcp",
    )
    first = await service.claim(signed_in=True, account=None)
    assert first["url"] == "https://acme.com/1"
    await service.finish(
        UUID(first["id"]), outcome="quota_exceeded", verdict="Quota exceeded", detail=None
    )
    # acme.com waits for the reset; beta.io goes on.
    second = await service.claim(signed_in=True, account=None)
    assert second["url"] == "https://beta.io/1"
    assert await service.claim(signed_in=True, account=None) is None
    views = {v["url"]: v for v in await service.recent(project.id)}
    assert views["https://acme.com/1"]["state"] == "waiting_for_quota"
    assert "next_try_at" in views["https://acme.com/2"]
    # A page asked for after the limit waits for the same reset.
    [late] = await service.request(
        project.id, ["https://acme.com/3"], requested_by="u", source="mcp"
    )
    assert late["next_try_at"] == views["https://acme.com/1"]["next_try_at"]


async def test_a_row_the_worker_keeps_dropping_ends_failed(db):
    project = await _project(db)
    service = SearchIndexing(db.pool)
    await service.set_property(project.id, "https://acme.com/")
    await service.request(project.id, ["https://acme.com/x"], requested_by="u", source="mcp")
    for _ in range(3):
        assert await service.claim(signed_in=True, account=None) is not None
        await db.pool.execute(
            "UPDATE search_indexing_requests SET lease_until = now() - interval '1 second'"
        )
    assert await service.claim(signed_in=True, account=None) is None
    [view] = await service.recent(project.id)
    assert view["state"] == "failed" and "three times" in view["detail"]


async def test_worker_endpoints_need_the_secret(db):
    app = FastAPI()
    app.include_router(search_indexing_api.router)
    app.state.settings = SimpleNamespace(search_indexing_worker_token=None)
    app.state.runtime = SimpleNamespace(database=db)
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")
    body = {"signed_in": True}
    assert (await client.post("/api/search-indexing/worker/claim", json=body)).status_code == 404
    app.state.settings = SimpleNamespace(search_indexing_worker_token=SecretStr(TOKEN))
    assert (await client.post("/api/search-indexing/worker/claim", json=body)).status_code == 401
    wrong = {"Authorization": "Bearer nope"}
    assert (
        await client.post("/api/search-indexing/worker/claim", json=body, headers=wrong)
    ).status_code == 401
    ok = {"Authorization": f"Bearer {TOKEN}"}
    response = await client.post("/api/search-indexing/worker/claim", json=body, headers=ok)
    assert response.status_code == 200 and response.json() == {"job": None}
    unclaimed = await client.post(
        f"/api/search-indexing/worker/requests/{uuid4()}",
        json={"outcome": "requested"},
        headers=ok,
    )
    assert unclaimed.status_code == 409
    bad = await client.post(
        f"/api/search-indexing/worker/requests/{uuid4()}",
        json={"outcome": "indexed!"},
        headers=ok,
    )
    assert bad.status_code == 422
