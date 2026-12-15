"""Server-Timing on API responses and the slow-request log line; disposable Postgres only."""

import logging
import re

import asyncpg
import httpx
from fastapi import FastAPI, Request
from test_procedure_publication import publication_db as publication_db

from tin_lite import request_timing
from tin_lite.request_timing import RequestTimingMiddleware, watch_queries

TWO_QUERIES = r'db;dur=[\d.]+;desc="2 queries, 2 resets", app;dur=[\d.]+'


async def timed_pool(database):
    return await asyncpg.create_pool(database._dsn, min_size=1, max_size=2, init=watch_queries)


def timed_app(pool) -> FastAPI:
    app = FastAPI()
    app.add_middleware(RequestTimingMiddleware)

    @app.get("/api/projects/{project_id}/thing")
    async def thing(project_id: str, request: Request):
        # Stands in for require_user, which marks a signed-in request this way.
        if request.headers.get("authorization"):
            request.state.tin_auth = object()
        await pool.fetchval("SELECT 1")
        await pool.fetchval("SELECT 2")
        return {"project_id": project_id}

    @app.get("/sign-in")
    async def page():
        await pool.fetchval("SELECT 1")
        return {}

    return app


async def test_api_responses_say_how_long_postgres_took(publication_db):
    pool = await timed_pool(publication_db)
    try:
        transport = httpx.ASGITransport(app=timed_app(pool))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            signed_in = {"authorization": "Bearer synthetic"}
            api = await client.get("/api/projects/p-1/thing", headers=signed_in)
            again = await client.get("/api/projects/p-2/thing", headers=signed_in)
            anonymous = await client.get("/api/projects/p-3/thing")
            page = await client.get("/sign-in")
            # Queries outside any request (a worker, a timer) are not counted anywhere.
            await pool.fetchval("SELECT 3")
    finally:
        await pool.close()
    assert api.json() == {"project_id": "p-1"}
    for response in (api, again):
        timing = response.headers["server-timing"]
        assert re.fullmatch(TWO_QUERIES, timing), timing
    assert "server-timing" not in page.headers
    # Someone not signed in learns nothing about Tin's queries.
    assert anonymous.status_code == 200
    assert "server-timing" not in anonymous.headers


async def test_a_slow_request_logs_its_route_not_its_path(publication_db, monkeypatch, caplog):
    monkeypatch.setattr(request_timing, "SLOW_REQUEST_SECONDS", 0)
    pool = await timed_pool(publication_db)
    try:
        transport = httpx.ASGITransport(app=timed_app(pool))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            with caplog.at_level(logging.WARNING, logger="tin_lite.request_timing"):
                await client.get("/api/projects/secret-id/thing")
                await client.get("/api/nothing-here")
    finally:
        await pool.close()
    lines = [record.getMessage() for record in caplog.records]
    assert any(
        "GET /api/projects/{project_id}/thing status=200" in line and "queries=2 resets=2" in line
        for line in lines
    ), lines
    assert any("GET unmatched status=404" in line for line in lines), lines
    assert not any("secret-id" in line for line in lines)
