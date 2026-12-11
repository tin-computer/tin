"""Reading Bing Webmaster Tools and ChatGPT Business Hub: the operator gate, the queue and its
receipts, and the worker's endpoints (console_jobs.py)."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
from disposable_db import migrated_database
from fastapi import FastAPI
from pydantic import SecretStr

from tin_lite import console_jobs_api
from tin_lite.console_jobs import (
    ConsoleError,
    ConsoleJobs,
    catalog,
    kind_for,
    next_utc_midnight,
    normalize_site,
    site_for_url,
)

TOKEN = "c" * 40


def test_sites_normalize_per_source():
    assert normalize_site("bing", "https://WWW.Acme.com") == "https://www.acme.com/"
    assert normalize_site("bing", "https://acme.com/blog") == "https://acme.com/blog/"
    assert normalize_site("chatgpt", "https://www.Acme.com/about") == "acme.com"
    assert normalize_site("chatgpt", "acme.com") == "acme.com"
    for source, bad in (
        ("bing", "acme.com"),
        ("bing", "ftp://acme.com/"),
        ("chatgpt", "localhost"),
        ("chatgpt", ""),
        ("yandex", "https://acme.com/"),
    ):
        with pytest.raises(ConsoleError):
            normalize_site(source, bad)


def test_kinds_and_sites():
    assert kind_for("bing", "submit_urls").action
    assert not kind_for("chatgpt", "business_hub").action
    with pytest.raises(ConsoleError, match="choose one of"):
        kind_for("chatgpt", "submit_urls")
    names = {entry["name"] for entry in catalog()["bing"]}
    assert {"ai_performance", "url_inspection", "submit_sitemap"} <= names
    sites = ["https://acme.com/", "https://acme.com/blog/"]
    assert site_for_url("https://acme.com/blog/post", sites) == "https://acme.com/blog/"
    assert site_for_url("https://acme.com/pricing", sites) == "https://acme.com/"
    assert site_for_url("https://www.acme.com/", sites) == "https://acme.com/"
    assert site_for_url("https://www.acme.com/blog/post", sites) == "https://acme.com/"
    assert site_for_url("https://notacme.com/", sites) is None
    assert next_utc_midnight(datetime(2026, 12, 11, 13, 0, tzinfo=UTC)) == datetime(
        2026, 12, 12, 0, 5, tzinfo=UTC
    )


@pytest.fixture
async def db():
    async with migrated_database(max_size=5) as database:
        yield database


async def _project(db, name="Acme"):
    return await db.create_project(name=name, state_repo_id=f"repo-{uuid4().hex[:8]}")


async def test_nothing_is_queued_until_an_operator_opens_a_site(db):
    project = await _project(db)
    service = ConsoleJobs(db.pool)
    with pytest.raises(ConsoleError, match="operator"):
        await service.ask(project.id, "bing", "site_summary", requested_by="u", asked_by="mcp")
    await service.set_site(project.id, "bing", "https://www.acme.com/")
    await service.set_site(project.id, "chatgpt", "acme.com")
    assert await service.sites(project.id) == {
        "bing": ["https://www.acme.com/"],
        "chatgpt": ["acme.com"],
    }
    job = await service.ask(project.id, "bing", "ai_performance", requested_by="u", asked_by="mcp")
    assert job["state"] == "waiting" and job["site"] == "https://www.acme.com/"
    assert job["params"] == {"days": 30}
    # The same read while it waits returns the same receipt.
    again = await service.ask(
        project.id, "bing", "ai_performance", requested_by="v", asked_by="mcp", args={"days": 30}
    )
    assert again["job_id"] == job["job_id"] and again["repeat"]
    with pytest.raises(ConsoleError, match="reads 7, 30, 90"):
        await service.ask(
            project.id,
            "bing",
            "ai_performance",
            requested_by="u",
            asked_by="mcp",
            args={"days": 365},
        )
    hub = await service.ask(project.id, "chatgpt", "business_hub", requested_by="u", asked_by="cli")
    assert hub["params"] == {"days": 28} and hub["site"] == "acme.com"


async def test_pages_must_sit_inside_one_opened_site(db):
    project = await _project(db)
    service = ConsoleJobs(db.pool)
    await service.set_site(project.id, "bing", "https://acme.com/")
    await service.set_site(project.id, "bing", "https://docs.acme.com/")
    with pytest.raises(ConsoleError, match="several"):
        await service.ask(project.id, "bing", "site_summary", requested_by="u", asked_by="mcp")
    with pytest.raises(ConsoleError, match="isn't inside"):
        await service.ask(
            project.id,
            "bing",
            "submit_urls",
            requested_by="u",
            asked_by="mcp",
            args={"urls": ["https://evil.io/"]},
        )
    with pytest.raises(ConsoleError, match="one site"):
        await service.ask(
            project.id,
            "bing",
            "submit_urls",
            requested_by="u",
            asked_by="mcp",
            args={"urls": ["https://acme.com/a", "https://docs.acme.com/b"]},
        )
    with pytest.raises(ConsoleError, match="at most 20"):
        await service.ask(
            project.id,
            "bing",
            "url_inspection",
            requested_by="u",
            asked_by="mcp",
            args={"urls": [f"https://acme.com/{i}" for i in range(21)]},
        )
    with pytest.raises(ConsoleError, match="isn't opened"):
        await service.ask(
            project.id,
            "bing",
            "crawl_issues",
            requested_by="u",
            asked_by="mcp",
            site="https://other.com/",
        )
    job = await service.ask(
        project.id,
        "bing",
        "submit_urls",
        requested_by="u",
        asked_by="mcp",
        args={"urls": ["https://docs.acme.com/b#x", "https://docs.acme.com/b"]},
    )
    assert job["site"] == "https://docs.acme.com/"
    assert job["params"] == {"urls": ["https://docs.acme.com/b"]}
    sitemap = await service.ask(
        project.id,
        "bing",
        "submit_sitemap",
        requested_by="u",
        asked_by="mcp",
        args={"sitemap": "https://acme.com/sitemap.xml"},
    )
    assert sitemap["site"] == "https://acme.com/"


async def test_the_worker_answers_and_a_fresh_read_is_reused(db):
    project = await _project(db)
    service = ConsoleJobs(db.pool)
    await service.set_site(project.id, "bing", "https://acme.com/")
    await service.set_site(project.id, "chatgpt", "acme.com")
    job = await service.ask(project.id, "bing", "site_summary", requested_by="u", asked_by="mcp")
    await service.ask(project.id, "chatgpt", "business_hub", requested_by="u", asked_by="mcp")
    assert (await service.worker_status("bing"))["state"] == "never_seen"
    assert await service.claim("bing", signed_in=False, account=None) is None
    assert (await service.worker_status("bing"))["state"] == "sign_in_needed"
    claimed = await service.claim("bing", signed_in=True, account="ops@example.com")
    assert claimed["id"] == job["job_id"] and claimed["kind"] == "site_summary"
    assert claimed["params"] == {"days": 30}
    # Each source's worker sees only its own jobs, and a leased job isn't handed out twice.
    assert await service.claim("bing", signed_in=True, account=None) is None
    other = await service.claim("chatgpt", signed_in=True, account=None)
    assert other["kind"] == "business_hub"
    assert not await service.finish(
        "chatgpt", UUID(claimed["id"]), outcome="done", detail=None, result=None
    )
    with pytest.raises(ConsoleError, match="list"):
        await service.finish(
            "bing", UUID(claimed["id"]), outcome="done", detail=None, result={"rows": 3}
        )
    assert await service.finish(
        "bing",
        UUID(claimed["id"]),
        outcome="done",
        detail=None,
        result={"summary": {"clicks": 12}, "rows": [{"day": "2026-12-10", "clicks": 2}]},
    )
    view = await service.job(project.id, UUID(claimed["id"]))
    assert view["state"] == "done" and view["summary"] == {"clicks": 12}
    assert view["rows"] == [{"day": "2026-12-10", "clicks": 2}] and view["row_count"] == 1
    assert "rows" not in (await service.recent(project.id))[0]
    again = await service.ask(project.id, "bing", "site_summary", requested_by="u", asked_by="mcp")
    assert again["repeat"] and again["job_id"] == job["job_id"]
    fresh = await service.ask(
        project.id, "bing", "site_summary", requested_by="u", asked_by="mcp", fresh=True
    )
    assert fresh["job_id"] != job["job_id"]
    # A job of another project is not readable.
    stranger = await _project(db, "Beta")
    assert await service.job(stranger.id, UUID(claimed["id"])) is None


async def test_a_full_submission_quota_holds_the_sites_submissions(db):
    project = await _project(db)
    service = ConsoleJobs(db.pool)
    await service.set_site(project.id, "bing", "https://acme.com/")
    first = await service.ask(
        project.id,
        "bing",
        "submit_urls",
        requested_by="u",
        asked_by="mcp",
        args={"urls": ["https://acme.com/1"]},
    )
    await service.ask(
        project.id,
        "bing",
        "submit_urls",
        requested_by="u",
        asked_by="mcp",
        args={"urls": ["https://acme.com/2"]},
    )
    await service.ask(project.id, "bing", "crawl_issues", requested_by="u", asked_by="mcp")
    claimed = await service.claim("bing", signed_in=True, account=None)
    assert claimed["id"] == first["job_id"]
    await service.finish(
        "bing", UUID(claimed["id"]), outcome="quota_exceeded", detail=None, result=None
    )
    # The submissions wait for Bing's reset; the read goes on.
    nxt = await service.claim("bing", signed_in=True, account=None)
    assert nxt["kind"] == "crawl_issues"
    assert await service.claim("bing", signed_in=True, account=None) is None
    views = {v["job_id"]: v for v in await service.recent(project.id)}
    assert views[first["job_id"]]["state"] == "waiting_for_quota"
    late = await service.ask(
        project.id,
        "bing",
        "submit_urls",
        requested_by="u",
        asked_by="mcp",
        args={"urls": ["https://acme.com/3"]},
    )
    assert late["next_try_at"] == views[first["job_id"]]["next_try_at"]


async def test_a_job_the_worker_keeps_dropping_ends_failed(db):
    project = await _project(db)
    service = ConsoleJobs(db.pool)
    await service.set_site(project.id, "chatgpt", "acme.com")
    await service.ask(project.id, "chatgpt", "business_hub", requested_by="u", asked_by="mcp")
    for _ in range(3):
        assert await service.claim("chatgpt", signed_in=True, account=None) is not None
        await db.pool.execute("UPDATE console_jobs SET lease_until = now() - interval '1 second'")
    assert await service.claim("chatgpt", signed_in=True, account=None) is None
    [view] = await service.recent(project.id)
    assert view["state"] == "failed" and "three times" in view["detail"]
    # Released jobs wait again without counting the try.
    await service.ask(
        project.id, "chatgpt", "business_hub", requested_by="u", asked_by="mcp", args={"days": 7}
    )
    job = await service.claim("chatgpt", signed_in=True, account=None)
    assert await service.release("chatgpt", UUID(job["id"]))
    assert not await service.release("chatgpt", UUID(job["id"]))


async def test_worker_endpoints_need_the_secret(db):
    app = FastAPI()
    app.include_router(console_jobs_api.router)
    app.state.settings = SimpleNamespace(console_worker_token=None)
    app.state.runtime = SimpleNamespace(database=db)
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")
    body = {"signed_in": True}
    assert (await client.post("/api/console/worker/bing/claim", json=body)).status_code == 404
    app.state.settings = SimpleNamespace(console_worker_token=SecretStr(TOKEN))
    assert (await client.post("/api/console/worker/bing/claim", json=body)).status_code == 401
    ok = {"Authorization": f"Bearer {TOKEN}"}
    response = await client.post("/api/console/worker/bing/claim", json=body, headers=ok)
    assert response.status_code == 200 and response.json() == {"job": None}
    assert (
        await client.post("/api/console/worker/yandex/claim", json=body, headers=ok)
    ).status_code == 422
    unclaimed = await client.post(
        f"/api/console/worker/bing/jobs/{uuid4()}", json={"outcome": "done"}, headers=ok
    )
    assert unclaimed.status_code == 409
    bad = await client.post(
        f"/api/console/worker/bing/jobs/{uuid4()}", json={"outcome": "great"}, headers=ok
    )
    assert bad.status_code == 422
