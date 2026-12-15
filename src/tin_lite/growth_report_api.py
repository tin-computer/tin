"""Where tin.computer's Growth Channel Report form reaches Tin, and where its pages read back.

- `POST /webhooks/growth-report`: tin.computer posts each request with a bearer secret. Tin
  keeps it and starts `growth.channel_report` on the team project. Repeats and bursts are kept
  but skipped: one email per address and one report per site every 30 days, and at most 40
  requests a day. These are runaway guards, far above real use; they stop the form being used
  to send our email to one address again and again.
- `GET /api/public/growth-reports/<slug>`: the page's data, for tin.computer's /report/<slug>.
  The slug ends in twelve random characters; an unknown one is a 404.
- `GET /api/public/growth-reports/<slug>/logos/<n>`: the five companies' logos, read from their
  sites, raster only.

The main process sweeps requests whose start failed (or arrived while it restarted) and starts
them; a request that can't start after five tries keeps its reason.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import re
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from tin_lite import growth_report as gr

logger = logging.getLogger(__name__)
router = APIRouter()

EMAIL = re.compile(r"[^\s@]{1,64}@[^\s@]{1,190}\.[^\s@]{2,24}")
GMAIL = {"gmail.com", "googlemail.com"}
# The same address in SQL as `canonical` makes it, for the stored rows.
CANONICAL_SQL = """CASE WHEN split_part(email, '@', 2) IN ('gmail.com', 'googlemail.com')
    THEN replace(split_part(split_part(email, '@', 1), '+', 1), '.', '') || '@gmail.com'
    ELSE split_part(split_part(email, '@', 1), '+', 1) || '@' || split_part(email, '@', 2) END"""
# Runaway guard for one mail domain: far above the few requests a day the form gets.
MAIL_DOMAIN_DAILY = 10


def canonical(email: str) -> str:
    """One address however it's written: no +tag, and Gmail's dots dropped."""

    local, _, host = email.partition("@")
    local = local.split("+", 1)[0]
    if host in GMAIL:
        return local.replace(".", "") + "@gmail.com"
    return f"{local}@{host}"


BODY_BYTES = 16_000
START_ATTEMPTS = 5
START_WITHIN = timedelta(days=2)
SWEEP_SECONDS = 60
ATTRIBUTION_KEYS = {
    "gclid",
    "gbraid",
    "wbraid",
    "li_fat_id",
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "landing_path",
}

_starting: set[asyncio.Task] = set()


def _text(value: Any, limit: int) -> str | None:
    return value.strip()[:limit] or None if isinstance(value, str) else None


def _authorized(request: Request, settings) -> bool:
    secret = getattr(settings, "growth_report_secret", None)
    if secret is None or not secret.get_secret_value():
        return False
    given = request.headers.get("authorization", "")
    expected = "Bearer " + secret.get_secret_value()
    return hmac.compare_digest(given.encode(), expected.encode())


async def receive(db, settings, body: dict) -> dict:
    """Keep one request and decide whether it runs. Returns its ID and status."""

    team = getattr(settings, "work_team_project_id", None)
    if team is None:
        raise LookupError("No team project is set for Growth Channel Reports.")
    email = str(body.get("email") or "").strip().lower()[:254]
    domain = gr.domain_of(body.get("site"))
    if not EMAIL.fullmatch(email) or not domain:
        raise ValueError("A site and an email are required.")
    attribution = (
        {
            k: str(v)[:300]
            for k, v in (body.get("attribution") or {}).items()
            if k in ATTRIBUTION_KEYS and isinstance(v, str) and v.strip()
        }
        if isinstance(body.get("attribution"), dict)
        else {}
    )
    request_id = uuid4()
    async with db.pool.acquire() as conn, conn.transaction():
        # One request at a time decides the guards, so a burst can't slip past them.
        await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('growth_reports', 0))")
        reason = None
        if (
            await conn.fetchval(
                """SELECT count(*) FROM growth_reports
               WHERE created_at > now() - interval '1 day' AND status <> 'skipped'""",
            )
            >= gr.DAILY_REQUESTS
        ):
            reason = f"More than {gr.DAILY_REQUESTS} requests today"
        elif await conn.fetchval(
            f"""SELECT 1 FROM growth_reports
               WHERE {CANONICAL_SQL} = $1 AND status NOT IN ('skipped', 'failed')
                 AND created_at > now() - make_interval(days => $2)""",  # noqa: S608 - constant
            canonical(email),
            gr.REPEAT_DAYS,
        ):
            reason = f"This address asked in the last {gr.REPEAT_DAYS} days"
        elif (
            await conn.fetchval(
                """SELECT count(*) FROM growth_reports
                   WHERE split_part(email, '@', 2) = $1 AND status <> 'skipped'
                     AND created_at > now() - interval '1 day'""",
                email.partition("@")[2],
            )
            >= MAIL_DOMAIN_DAILY
        ):
            reason = f"More than {MAIL_DOMAIN_DAILY} requests today from one mail domain"
        elif await conn.fetchval(
            """SELECT 1 FROM growth_reports
               WHERE domain = $1 AND status NOT IN ('skipped', 'failed')
                 AND created_at > now() - make_interval(days => $2)""",
            domain,
            gr.REPEAT_DAYS,
        ):
            reason = f"This site got a report in the last {gr.REPEAT_DAYS} days"
        await conn.execute(
            """INSERT INTO growth_reports
                   (id, project_id, email, domain, typed, surface, page, attribution, status,
                    reason)
               VALUES ($1, $2, $3, $4, $5, $6, $7, $8::jsonb, $9, $10)""",
            request_id,
            UUID(str(team)),
            email,
            domain,
            _text(body.get("typed"), 300),
            _text(body.get("surface"), 80),
            _text(body.get("page"), 300),
            json.dumps(attribution),
            "skipped" if reason else "waiting",
            reason,
        )
    return {"id": str(request_id), "status": "skipped" if reason else "waiting", "reason": reason}


async def start(runtime, settings, request_id: UUID) -> UUID | None:
    """Start the request's run, once (the start's idempotency key is the request)."""

    from tin_lite.run_service import start_workflow_run

    db = runtime.database
    row = await db.pool.fetchrow(
        "SELECT id, project_id, status, run_id FROM growth_reports WHERE id = $1", request_id
    )
    if row is None or row["status"] != "waiting" or row["run_id"] is not None:
        return None
    member = getattr(settings, "growth_report_member", None)
    try:
        if not member:
            raise RuntimeError("No member is set to start Growth Channel Reports.")
        workflow = await db.get_workflow(gr.WORKFLOW_ID)
        if workflow is None:
            raise RuntimeError("Growth Channel Reports aren't available here.")
        run = await start_workflow_run(
            runtime=runtime,
            settings=settings,
            workflow=workflow,
            project_id=row["project_id"],
            started_by_clerk_user_id=member,
            start_idempotency_key=f"growth-report:{row['id']}",
            input_payload={"request": str(row["id"])},
            trigger_source="api",
            _growth_report=True,
        )
    except Exception as exc:  # noqa: BLE001 - kept with its reason; later sweeps retry
        from tin_lite.failures import public_error_text

        logger.warning("A Growth Channel Report didn't start: %s", type(exc).__name__)
        reason = public_error_text(exc, "Tin couldn't start this report.")
        await db.pool.execute(
            """UPDATE growth_reports SET start_attempts = start_attempts + 1,
                   status = CASE WHEN start_attempts + 1 >= $3 THEN 'failed' ELSE status END,
                   reason = $2, updated_at = now()
               WHERE id = $1""",
            row["id"],
            (reason or type(exc).__name__)[:500],
            START_ATTEMPTS,
        )
        return None
    await db.pool.execute(
        """UPDATE growth_reports SET run_id = $2, updated_at = now()
           WHERE id = $1 AND run_id IS NULL""",
        row["id"],
        run.id,
    )
    return run.id


async def _start_quietly(runtime, settings, request_id: UUID) -> None:
    try:
        await start(runtime, settings, request_id)
    except Exception:  # noqa: BLE001 - the sweep tries again
        logger.exception("Growth Channel Report start failed")


async def settled() -> None:
    """Wait for run starts under way (tests need to)."""

    await asyncio.gather(*list(_starting), return_exceptions=True)


async def sweep(runtime, settings, limit: int = 10) -> int:
    rows = await runtime.database.pool.fetch(
        """SELECT id FROM growth_reports
           WHERE status = 'waiting' AND run_id IS NULL AND created_at > now() - $1::interval
           ORDER BY created_at LIMIT $2""",
        START_WITHIN,
        limit,
    )
    started = 0
    for row in rows:
        if await start(runtime, settings, row["id"]) is not None:
            started += 1
    return started


async def waiting_reports_loop(runtime, settings) -> None:
    while True:
        try:
            await sweep(runtime, settings)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("Growth Channel Report sweep failed")
        await asyncio.sleep(SWEEP_SECONDS)


@router.post("/webhooks/growth-report", include_in_schema=False)
async def growth_report_webhook(request: Request) -> Response:
    settings = request.app.state.settings
    if not _authorized(request, settings):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    raw = await request.body()
    if len(raw) > BODY_BYTES:
        return JSONResponse({"error": "too large"}, status_code=413)
    try:
        body = json.loads(raw)
        if not isinstance(body, dict):
            raise ValueError("not an object")
    except ValueError:
        return JSONResponse({"error": "invalid JSON"}, status_code=400)
    runtime = request.app.state.runtime
    try:
        kept = await receive(runtime.database, settings, body)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except LookupError as exc:
        return JSONResponse({"error": str(exc)}, status_code=503)
    if kept["status"] == "waiting":
        task = asyncio.create_task(
            _start_quietly(runtime, settings, UUID(kept["id"])), name="growth-report-start"
        )
        _starting.add(task)
        task.add_done_callback(_starting.discard)
    return JSONResponse({"ok": True, "status": kept["status"]})


SLUG = re.compile(r"[a-z0-9-]{3,80}-[a-z0-9]{12}")


@router.get("/api/public/growth-reports/{slug}", include_in_schema=False)
async def growth_report_page(slug: str, request: Request) -> Response:
    if not SLUG.fullmatch(slug):
        return JSONResponse({"error": "not found"}, status_code=404)
    report = await request.app.state.runtime.database.pool.fetchval(
        "SELECT report FROM growth_reports WHERE slug = $1 AND report IS NOT NULL", slug
    )
    if report is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    body = report if isinstance(report, str) else json.dumps(report)
    return Response(
        content=body,
        media_type="application/json",
        headers={"Cache-Control": "public, max-age=300", "X-Robots-Tag": "noindex"},
    )


@router.get("/api/public/growth-reports/{slug}/logos/{position}", include_in_schema=False)
async def growth_report_logo(slug: str, position: int, request: Request) -> Response:
    if not SLUG.fullmatch(slug) or not 0 <= position <= 4:
        return Response(status_code=404)
    row = await request.app.state.runtime.database.pool.fetchrow(
        """SELECT l.content_type, l.body FROM growth_report_logos l
           JOIN growth_reports r ON r.id = l.report_id
           WHERE r.slug = $1 AND l.position = $2""",
        slug,
        position,
    )
    if row is None:
        return Response(status_code=404)
    return Response(
        content=bytes(row["body"]),
        media_type=row["content_type"],
        headers={
            "Cache-Control": "public, max-age=86400",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
        },
    )
