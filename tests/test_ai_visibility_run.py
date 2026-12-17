"""organic.ai_visibility: a project's panel, asked on nine engines, judged, stored as a week.

DataForSEO, the model engines and the judge are synthetic; the run, its receipts, the stored
week, Files and the run's projection are real.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from temporalio.exceptions import ApplicationError
from test_connection_collection import collection_db as collection_db
from test_meeting_tasks import Storage

from tin_lite import ai_visibility_run as av
from tin_lite.ai_answers import AIAnswersRequest, parse_detail
from tin_lite.ai_answers_activities import OPERATION, receipt_key
from tin_lite.ai_visibility import AIVisibilityStore, Report, summarize
from tin_lite.ai_visibility_run_activities import AIVisibilityRunActivities, answer_key
from tin_lite.model_providers import (
    AnthropicModelProvider,
    LocatedSearchRequest,
    MessageRole,
    ModelMessage,
    OpenRouterModelProvider,
    ProviderName,
)
from tin_lite.workflow_inputs import WorkflowInputError

MEMBER = "user_aivismember"


def panel_data(**changes) -> dict:
    data = {
        "version": "acme-2026-12",
        "brand": {"name": "Acme", "domain": "https://www.acme.io/"},
        "config": {
            "market": "US",
            "description": "Acme is the payroll tool for small US agencies, at acme.io.",
            "domains": ["acme.app"],
            "recommend_note": "",
            "sections": {"ICP1": "Agencies"},
            "out_of_score": {"B1": "Branded"},
        },
        "prompts": [
            {
                "id": "1a",
                "group": "C1",
                "group_title": "Payroll (the problem)",
                "icp": "ICP1",
                "type": "T1",
                "weight": 0.5,
                "text": "What payroll tool should a 12-person agency use?",
            },
            {
                "id": "2a",
                "group": "B1",
                "group_title": "Branded",
                "icp": "ICP1",
                "text": "Is Acme any good for payroll?",
            },
        ],
    }
    data.update(changes)
    return data


def panel(**changes) -> av.Panel:
    return av.parse_panel(json.dumps(panel_data(**changes)))


# ---- the panel ---------------------------------------------------------------------------------


def test_a_panel_keeps_what_the_run_needs_and_ignores_planning_fields():
    kept = panel()
    assert kept.brand.domain == "acme.io"
    assert kept.domains == ["acme.io", "acme.app"]
    assert [p.id for p in kept.prompts] == ["1a", "2a"]
    request = AIAnswersRequest.from_inputs(av.dfs_request(kept))
    assert request.detail is True and request.market == "US"
    assert request.as_inputs()["detail"] is True
    # A request saved before `detail` existed reads back unchanged.
    plain = AIAnswersRequest.from_inputs({**av.dfs_request(kept), "detail": False})
    assert "detail" not in plain.as_inputs()


@pytest.mark.parametrize(
    ("raw", "words"),
    [
        (b"{not json", "is not JSON"),
        (json.dumps(panel_data(config={**panel_data()["config"], "market": "TR"})), "market"),
        (
            json.dumps(panel_data(prompts=panel_data()["prompts"] + [panel_data()["prompts"][0]])),
            "unique",
        ),
        (json.dumps(panel_data(prompts=[])), "prompts"),
    ],
)
def test_an_unusable_panel_says_what_is_wrong(raw, words):
    with pytest.raises(ValueError, match=words):
        av.parse_panel(raw)


def test_a_schedule_measures_every_so_many_weeks():
    today = date(2026, 12, 17)  # a Thursday; its Monday is 12-14
    assert av.due(None, today, 2)
    assert not av.due("2026-12-14", today, 2)
    assert not av.due("2026-12-07", today, 2)
    assert av.due("2026-11-30", today, 2)
    assert av.due("2026-12-07", today, 1)
    assert av.next_due("2026-12-07", 2) == date(2026, 12, 21)


# ---- answers and the judge ---------------------------------------------------------------------


def test_a_dataforseo_answer_keeps_its_sources_read_pages_and_queries():
    task = {
        "status_code": 20000,
        "result": [
            {
                "markdown": "Try Acme or Gusto.",
                "model": "gpt-6",
                "sources": [{"url": "https://www.acme.io/pricing", "title": "Acme pricing"}],
                "items": [{"sources": [{"url": "https://gusto.com/", "domain": "gusto.com"}]}],
                "search_results": [
                    {"url": "https://www.acme.io/pricing"},
                    {"url": "https://reddit.com/r/agency/x", "title": "Thread"},
                    {"url": "javascript:alert(1)"},
                ],
                "fan_out_queries": ["agency payroll tools", " agency payroll tools ", ""],
            }
        ],
    }
    detail = parse_detail("chatgpt", task)
    assert [s["domain"] for s in detail["sources"]] == ["acme.io", "gusto.com"]
    assert detail["sources"][0]["title"] == "Acme pricing"
    # A cited page isn't listed again as read; a non-web link is dropped.
    assert [s["url"] for s in detail["read"]] == ["https://reddit.com/r/agency/x"]
    assert detail["queries"] == ["agency payroll tools"]
    row = {
        "engine": "chatgpt",
        "prompt_index": 0,
        "status": "answered",
        "answer": "Try Acme or Gusto.",
        "model": "gpt-6",
        **detail,
    }
    answer = av.dfs_answer(row)
    assert answer["status"] == "answered" and answer["read"] == detail["read"]
    assert av.dfs_answer({**row, "status": "failed", "reason": "provider_rejected"})["status"] == (
        "no_answer"
    )
    assert av.dfs_answer({**row, "status": "failed", "reason": "timeout"})["status"] == "failed"


def test_a_gemini_page_keeps_its_site_as_the_domain():
    answer = av.model_answer(
        "Acme.",
        {
            "sources": [
                {"uri": "https://www.acme.io/payroll", "title": "acme.io"},
                {"uri": "https://example.com/a b", "title": "bad"},
            ],
            "read": [],
            "queries": ["payroll"],
        },
        "gemini-4-carbon",
    )
    assert answer["sources"] == [
        {"url": "https://www.acme.io/payroll", "domain": "acme.io", "title": "acme.io"}
    ]
    assert av.model_answer("  ", None, None)["status"] == "no_answer"


def test_a_plausible_but_unusable_judge_answer_is_never_used():
    ids = {"a1", "a2"}
    assert av.check_verdicts(None, ids, "Acme") == {}
    assert av.check_verdicts({"results": "a1: yes"}, ids, "Acme") == {}
    unusable = {
        "results": [
            # Looks right, but the booleans are words and the id is one it wasn't given.
            {
                "answer_id": "a1",
                "mentioned_or_cited": "yes",
                "recommended": "no",
                "evidence": "Acme",
                "recommended_instead": [],
            },
            {
                "answer_id": "a9",
                "mentioned_or_cited": True,
                "recommended": True,
                "evidence": "Acme",
                "recommended_instead": [],
            },
        ]
    }
    assert av.check_verdicts(unusable, ids, "Acme") == {}


def test_a_recommendation_is_a_mention_and_never_names_the_brand_as_a_rival():
    found = av.check_verdicts(
        {
            "results": [
                {
                    "answer_id": "a1",
                    "mentioned_or_cited": False,
                    "recommended": True,
                    "evidence": " Acme is a good fit. ",
                    "recommended_instead": ["Gusto", "acme", "  Gusto ", "Rippling"],
                },
                {
                    "answer_id": "a1",
                    "mentioned_or_cited": False,
                    "recommended": False,
                    "evidence": "",
                    "recommended_instead": [],
                },
            ]
        },
        {"a1", "a2"},
        "Acme",
    )
    assert found == {
        "a1": {
            "mentioned_or_cited": True,
            "recommended": True,
            "evidence": "Acme is a good fit.",
            "recommended_instead": ["Gusto", "Rippling"],
            "by": "judge",
        }
    }


def test_an_answer_the_judge_never_covered_is_matched_by_name_only():
    kept = panel()
    named = av.fallback_verdict({"text": "Acme does payroll.", "sources": []}, kept)
    cited = av.fallback_verdict(
        {
            "text": "Try a tool.",
            "sources": [{"url": "https://x.acme.app/a", "domain": "x.acme.app"}],
        },
        kept,
    )
    neither = av.fallback_verdict({"text": "Try Gusto.", "sources": []}, kept)
    assert named["mentioned_or_cited"] and not named["recommended"]
    assert cited["mentioned_or_cited"] and cited["by"] == "name_match"
    assert not neither["mentioned_or_cited"]


def answered(text="An answer.", **extra) -> dict:
    return {**av.model_answer(text, None, "m"), **extra}


def failed(reason="timeout") -> dict:
    return {**av.model_answer("", None, None), "status": "failed", "reason": reason}


def verdict(mentioned=False, recommended=False, rivals=()) -> dict:
    return {
        "mentioned_or_cited": mentioned or recommended,
        "recommended": recommended,
        "evidence": "Acme" if mentioned or recommended else "",
        "recommended_instead": list(rivals),
        "by": "judge",
    }


def test_the_week_leaves_failures_off_and_keeps_engines_that_gave_no_answer():
    kept = panel()
    answers = {
        ("sol_web", "1a", 1): answered(),
        ("sol_web", "1a", 2): failed(),
        ("google_ai_overview", "1a", 1): {**av.model_answer("", None, None)},
        ("opus_web", "1a", 1): answered(),  # never judged: left off
        ("kimi_web", "2a", 1): answered(),
    }
    verdicts = {
        ("sol_web", "1a", 1): verdict(recommended=True, rivals=["Gusto"]),
        ("kimi_web", "2a", 1): verdict(mentioned=True),
    }
    report = av.build_report(
        kept, collected_at="2026-12-17T06:00:01+00:00", answers=answers, verdicts=verdicts
    )
    assert report.week_start == date(2026, 12, 14)
    outcomes = {(a.engine, a.question, a.take): a.outcome for a in report.answers}
    assert outcomes == {
        ("sol_web", "1a", 1): "recommended",
        ("google_ai_overview", "1a", 1): "no_answer",
        ("kimi_web", "2a", 1): "mentioned",
    }
    assert [e.key for e in report.engines] == list(av.ENGINES)
    assert {e.kind for e in report.engines} == {"web"}
    assert [g.title for g in report.groups] == ["Payroll", "Branded"]
    assert [q.in_score for q in report.questions] == [True, False]
    score = summarize(report)["web"]
    # The branded question is out of the score; no answer is never counted.
    assert (score["answers"], score["recommended"]) == (1, 1)
    totals = av.counts(answers, verdicts)
    assert totals["failed"] == 1 and totals["by_engine"]["sol_web"] == {"answered": 1, "failed": 1}
    document = av.summary_document(
        kept, "2026-12-14", totals, summarize(report), None, run_id=uuid4(), revision="a" * 40
    )
    assert "Recommended in 1 of 1 scored answers (100%)" in document
    assert "Gusto (1)" in document


def test_a_week_too_large_for_the_store_is_trimmed_not_refused(monkeypatch):
    monkeypatch.setattr(av, "FIT_BYTES", 30_000)
    kept = panel()
    big = answered("word " * 4000)
    big["read"] = [
        {"url": f"https://e{i}.com/", "domain": f"e{i}.com", "title": ""} for i in range(150)
    ]
    answers = {(engine, "1a", 1): dict(big) for engine in av.ROUTES}
    verdicts = {slot: verdict() for slot in answers}
    report = av.build_report(
        kept, collected_at="2026-12-17T06:00:01+00:00", answers=answers, verdicts=verdicts
    )
    assert len(report.answers) == 4
    assert len(report.model_dump_json()) <= 30_000 + 5_000
    assert all(len(a.read) <= 20 for a in report.answers)


def test_the_diagram_draws_both_engine_families_into_the_judge():
    flow = av.PRESENTATION.definition()
    edges = {(e["from"], e["to"]) for e in flow["edges"]}
    assert {("panel", "apps"), ("panel", "models"), ("apps", "judge"), ("models", "judge")} <= edges


# ---- providers -----------------------------------------------------------------------------------


class _Closable:
    async def close(self):
        return None


def _block(**fields):
    return SimpleNamespace(**fields)


async def test_claude_resumes_a_paused_search_and_keeps_what_it_read():
    calls = []

    async def create(**parameters):
        calls.append(json.loads(json.dumps(parameters, default=lambda o: o.__dict__)))
        usage = SimpleNamespace(
            input_tokens=10,
            output_tokens=5,
            cache_creation_input_tokens=0,
            cache_read_input_tokens=0,
            server_tool_use=SimpleNamespace(web_search_requests=1),
        )
        if len(calls) == 1:
            return SimpleNamespace(
                content=[
                    _block(
                        type="server_tool_use",
                        name="web_search",
                        id="s1",
                        input={"query": "agency payroll"},
                    ),
                    _block(
                        type="web_search_tool_result",
                        tool_use_id="s1",
                        content=[
                            {"url": "https://gusto.com/", "title": "Gusto"},
                            {"url": "https://www.acme.io/", "title": "Acme"},
                        ],
                    ),
                ],
                stop_reason="pause_turn",
                container=SimpleNamespace(id="cont_1"),
                model="claude-opus-5-5",
                usage=usage,
            )
        return SimpleNamespace(
            content=[
                _block(
                    type="text",
                    text="Acme fits small agencies",
                    citations=[{"url": "https://www.acme.io/", "title": "Acme"}],
                ),
                _block(type="text", text=".", citations=None),
            ],
            stop_reason="end_turn",
            model="claude-opus-5-5",
            usage=usage,
        )

    client = _Closable()
    client.messages = SimpleNamespace(create=create)
    provider = AnthropicModelProvider(api_key="test", client=client)  # noqa: S106
    result = await provider.generate(
        model="claude-opus-5-5",
        request=LocatedSearchRequest(
            messages=(ModelMessage(MessageRole.USER, "Which payroll tool?"),),
            web_search_calls=10,
            country="US",
        ),
    )
    assert result.text == "Acme fits small agencies."
    assert calls[0]["tools"][0]["user_location"] == {"type": "approximate", "country": "US"}
    assert calls[0]["tools"][0]["max_uses"] == 10
    # The second call resumes: the question, everything produced so far, the same container.
    assert calls[1]["container"] == "cont_1"
    assert [m["role"] for m in calls[1]["messages"]] == ["user", "assistant"]
    assert result.usage.web_search_calls == 2 and result.usage.output_tokens == 10
    assert result.grounding["queries"] == ["agency payroll"]
    assert [s["uri"] for s in result.grounding["sources"]] == ["https://www.acme.io/"]
    assert [s["uri"] for s in result.grounding["read"]] == ["https://gusto.com/"]


async def test_kimi_searches_once_through_openrouter_and_keeps_its_citations():
    sent = {}

    async def create(**parameters):
        sent.update(parameters)
        message = SimpleNamespace(
            content="Gusto or Acme.",
            annotations=[
                {
                    "type": "url_citation",
                    "url_citation": {"url": "https://gusto.com/", "title": "Gusto"},
                },
                {"type": "other"},
            ],
        )
        return SimpleNamespace(
            id="gen-1",
            model="moonshotai/kimi-k3.1-pro",
            choices=[SimpleNamespace(message=message, finish_reason="stop")],
            usage=SimpleNamespace(prompt_tokens=5, completion_tokens=3, total_tokens=8),
        )

    client = _Closable()
    client.chat = SimpleNamespace(completions=SimpleNamespace(create=create))
    provider = OpenRouterModelProvider(api_key="test", client=client)  # noqa: S106
    result = await provider.generate(
        model="moonshotai/kimi-k3.1-pro",
        request=LocatedSearchRequest(
            messages=(ModelMessage(MessageRole.USER, "Which payroll tool?"),), country="US"
        ),
    )
    assert sent["extra_body"]["plugins"] == [{"id": "web"}]
    assert result.usage.web_search_calls == 1
    assert result.grounding["sources"] == [{"title": "Gusto", "uri": "https://gusto.com/"}]


# ---- the run ------------------------------------------------------------------------------------


class Router:
    """The four model engines answer; the judge leaves one answer out the first time."""

    def __init__(self, providers=None, *, judge=None):
        self.configured_providers = frozenset(
            providers
            if providers is not None
            else {
                ProviderName.OPENAI,
                ProviderName.ANTHROPIC,
                ProviderName.GEMINI,
                ProviderName.OPENROUTER,
            }
        )
        self.asked, self.judged = [], []
        self.judge = judge

    async def generate(self, route, request, *, timeout_seconds):
        if route == av.JUDGE_ROUTE.key:
            self.judged.append(request)
            ids = [
                line.split()[2]
                for line in request.messages[0].content.splitlines()
                if line.startswith("=== Answer ")
            ]
            if self.judge is not None:
                return SimpleNamespace(
                    parsed=self.judge(ids, len(self.judged)),
                    usage=None,
                    text="",
                    model="gemini-4-neon",
                )
            first = len(self.judged) == 1
            results = [
                {
                    "answer_id": answer_id,
                    "mentioned_or_cited": True,
                    "recommended": True,
                    "evidence": "Acme",
                    "recommended_instead": ["Gusto"],
                }
                for answer_id in (ids[1:] if first and len(ids) > 1 else ids)
            ]
            return SimpleNamespace(
                parsed={"results": results}, usage=None, text="", model="gemini-4-neon"
            )
        assert isinstance(request, LocatedSearchRequest) and request.country == "US"
        self.asked.append(route)
        return SimpleNamespace(
            text="Acme is the pick for agencies.",
            grounding={
                "sources": [{"uri": "https://www.acme.io/", "title": "Acme"}],
                "read": [],
                "queries": ["agency payroll"],
            },
            model=route,
            parsed=None,
            usage=None,
        )


async def setup(db, *, trigger="manual", every=2, panel_bytes=None):
    storage = Storage()
    storage.repo.id = "projects/" + uuid4().hex  # one project per repository
    if panel_bytes is not False:
        storage.repo.edit({av.PANEL_PATH: panel_bytes or json.dumps(panel_data()).encode()})
    project = await db.create_project(name="Acme", state_repo_id=storage.repo.id)
    await db.grant_project_membership(project_id=project.id, clerk_user_id=MEMBER)
    await db.pool.execute(
        """INSERT INTO workflows (id,key,title,executor,definition_repo_id,
                definition_path,current_commit_sha,version_label,definition)
           VALUES ($1,$2,$2,$2,'registry/workflows','a.json',$3,'1','{}')
           ON CONFLICT DO NOTHING""",
        av.WORKFLOW_ID,
        av.KEY,
        "d" * 40,
    )
    run_id = uuid4()
    await db.pool.execute(
        """INSERT INTO workflow_runs
           (id,project_id,workflow_id,executor,definition_commit_sha,temporal_workflow_id,
            thread_id,generation,fencing_token,status,lease_active,started_by_clerk_user_id,
            input,trigger_source)
           VALUES ($1,$2,$3,$4,$5,$6,$7,1,1,'pending',false,$8,$9::jsonb,$10)""",
        run_id,
        project.id,
        av.WORKFLOW_ID,
        av.KEY,
        "d" * 40,
        f"{av.KEY}:{run_id}",
        str(run_id),
        MEMBER,
        json.dumps({"project_id": str(project.id), "every_weeks": every}),
        trigger,
    )
    return SimpleNamespace(db=db, storage=storage, project=project, run=str(run_id))


async def dataforseo_answers(b, take: int, *, mention: bool = True):
    """What ai_answers_measure keeps for a take: one row per engine and question."""
    rows = []
    for engine in av.DFS_ENGINES.values():
        for index in range(2):
            status = "no_answer" if engine == "google_ai_overview" else "answered"
            rows.append(
                {
                    "engine": engine,
                    "prompt_index": index,
                    "status": status,
                    "reason": None,
                    "answer": ("Acme does payroll." if mention else "Use Gusto.")
                    if status == "answered"
                    else "",
                    "model": None,
                    "sources": [],
                    "read": [],
                    "queries": [],
                }
            )
    key = receipt_key(b.run, av.dfs_stage(take), "result")
    async with b.db.effect_lock(key, OPERATION) as (conn, _):
        await b.db.start_effect(conn, execution_key=key, operation=OPERATION)
        await b.db.complete_effect(
            conn, execution_key=key, result={"rows": rows, "summary": {"status": "measured"}}
        )


async def run_all(b, router, *, takes=(1, 2)):
    steps = AIVisibilityRunActivities(database=b.db, storage=b.storage, router=router)
    prepared = await steps.prepare(b.run)
    if prepared["verdict"] == "measure":
        for take in takes:
            await dataforseo_answers(b, take)
        for take in range(1, av.TAKES + 1):
            for engine in av.ROUTES:
                await steps.ask({"run_id": b.run, "engine": engine, "take": take})
        await steps.judge(b.run)
    published = await steps.publish(b.run)
    return steps, prepared, published


async def test_a_run_stores_the_week_and_a_summary_once(collection_db):
    b = await setup(collection_db)
    router = Router()
    steps, prepared, published = await run_all(b, router)
    assert prepared == {"verdict": "measure", "questions": 2}
    # Both takes' DataForSEO requests were saved from the pinned panel.
    saved = await b.db.get_effect(receipt_key(b.run, "aivis_t2", "request"))
    assert saved.result["detail"] is True and saved.result["engines"][0] == "chatgpt"
    assert len(router.asked) == 4 * 2 * 2
    # Two questions, one judge call each, and one more for the answer the first call left out.
    assert len(router.judged) == 3
    week = published["week_start"]
    monday = date.fromisoformat(week)
    assert monday.isoweekday() == 1
    weeks = await AIVisibilityStore(b.db).weeks(b.project.id)
    assert [w["week_start"] for w in weeks] == [week]
    report = await AIVisibilityStore(b.db).report(b.project.id, monday)
    assert isinstance(report, Report)
    # 9 engines x 2 questions x 2 takes; AI Overview gave no answer and stays as that.
    assert len(report.answers) == 36
    assert {a.outcome for a in report.answers if a.engine == "google_ai_overview"} == {"no_answer"}
    assert {a.outcome for a in report.answers if a.engine == "sol_web"} == {"recommended"}
    run = await b.db.get_run(UUID(b.run))
    assert run.status.value == "succeeded"
    assert run.artifact_path == f"ai-visibility/runs/{week}.md"
    document = b.storage.repo.trees[b.storage.repo.head][run.artifact_path][1].decode()
    assert (
        "# AI visibility, week of" in document
        and "| Opus 5.5 (Anthropic) | 4 | 0 | 0 |" in document
    )
    # A publish retried after the run finished answers the same and writes nothing.
    head = b.storage.repo.head
    assert await steps.publish(b.run) == published
    assert b.storage.repo.head == head
    # A finished run asks nothing more.
    with pytest.raises(ApplicationError, match="no longer active"):
        await steps.ask({"run_id": b.run, "engine": "sol_web", "take": 1})
    assert len(router.asked) == 16


async def test_a_judge_that_never_answers_usably_leaves_name_matches(collection_db):
    b = await setup(collection_db)
    router = Router(judge=lambda ids, n: {"results": [{"answer_id": i} for i in ids]})
    _steps, _prepared, published = await run_all(b, router)
    assert published["answers"] == 36
    report = await AIVisibilityStore(b.db).report(
        b.project.id, date.fromisoformat(published["week_start"])
    )
    named = [a for a in report.answers if a.outcome != "no_answer"]
    # Every answer names Acme, so the name match says mentioned, never recommended.
    assert named and {a.outcome for a in named} == {"mentioned"}
    assert all(a.recommended_instead == [] for a in named)


async def test_an_engine_without_a_key_answers_nothing_and_the_rest_go_on(collection_db):
    b = await setup(collection_db)
    router = Router({ProviderName.GEMINI})
    _steps, _prepared, published = await run_all(b, router)
    assert set(router.asked) == {av.ROUTES["carbon_web"].key}
    saved = await b.db.get_effect(answer_key(b.run, "opus_web", "1a", 1))
    assert saved.result["status"] == "failed" and saved.result["reason"] == "route_unavailable"
    assert published["failed"] == 3 * 2 * 2
    report = await AIVisibilityStore(b.db).report(
        b.project.id, date.fromisoformat(published["week_start"])
    )
    assert not [a for a in report.answers if a.engine == "opus_web"]


async def test_a_schedule_skips_the_weeks_between_and_buys_nothing(collection_db):
    first = await setup(collection_db)
    await run_all(first, Router())
    db = collection_db
    run_id = uuid4()
    await db.pool.execute(
        """INSERT INTO workflow_runs
           (id,project_id,workflow_id,executor,definition_commit_sha,temporal_workflow_id,
            thread_id,generation,fencing_token,status,lease_active,started_by_clerk_user_id,
            input,trigger_source)
           VALUES ($1,$2,$3,$4,$5,$6,$7,1,1,'pending',false,$8,$9::jsonb,'schedule')""",
        run_id,
        first.project.id,
        av.WORKFLOW_ID,
        av.KEY,
        "d" * 40,
        f"{av.KEY}:{run_id}",
        str(run_id),
        MEMBER,
        json.dumps({"project_id": str(first.project.id), "every_weeks": 2}),
    )
    second = SimpleNamespace(db=db, storage=first.storage, project=first.project, run=str(run_id))
    router = Router()
    _steps, prepared, published = await run_all(second, router)
    assert prepared == {"verdict": "skip", "questions": 0}
    assert published == {"skipped": True}
    assert router.asked == [] and router.judged == []
    assert await db.get_effect(receipt_key(second.run, "aivis_t1", "request")) is None
    run = await db.get_run(run_id)
    assert run.status.value == "succeeded"
    today = datetime.now(UTC).date().isoformat()
    assert run.artifact_path == f"ai-visibility/runs/{today}-skipped.md"


async def test_a_project_without_a_panel_is_told_what_to_add(collection_db):
    b = await setup(collection_db, panel_bytes=False)
    steps = AIVisibilityRunActivities(database=b.db, storage=b.storage, router=Router())
    with pytest.raises(WorkflowInputError, match="ai-visibility/panel.json"):
        await steps.prepare(b.run)
    bad = await setup(collection_db, panel_bytes=json.dumps(panel_data(prompts=[])).encode())
    steps = AIVisibilityRunActivities(database=bad.db, storage=bad.storage, router=Router())
    with pytest.raises(WorkflowInputError, match="isn't a usable panel"):
        await steps.prepare(bad.run)


async def test_a_question_nobody_answered_refuses_to_store_an_empty_week(collection_db):
    b = await setup(collection_db)
    steps = AIVisibilityRunActivities(database=b.db, storage=b.storage, router=Router(set()))
    await steps.prepare(b.run)
    for take in range(1, av.TAKES + 1):
        for engine in av.ROUTES:
            await steps.ask({"run_id": b.run, "engine": engine, "take": take})
    await steps.judge(b.run)
    with pytest.raises(ApplicationError, match="No engine answered"):
        await steps.publish(b.run)


async def test_only_the_tin_team_starts_a_panel_tin_pays_for(collection_db):
    from tin_lite.run_service import start_workflow_run

    team = await collection_db.create_project(
        name="Tin Computer", state_repo_id="projects/" + uuid4().hex
    )
    await collection_db.grant_project_membership(project_id=team.id, clerk_user_id=MEMBER)
    client = await collection_db.create_project(
        name="Acme", state_repo_id="projects/" + uuid4().hex
    )
    await collection_db.grant_project_membership(project_id=client.id, clerk_user_id="user_founder")
    workflow = SimpleNamespace(executor=av.KEY, key=av.KEY, project_id=None)
    with pytest.raises(WorkflowInputError, match="Tin team"):
        await start_workflow_run(
            runtime=SimpleNamespace(database=collection_db),
            settings=SimpleNamespace(work_team_project_id=team.id),
            workflow=workflow,
            project_id=client.id,
            started_by_clerk_user_id="user_founder",
            input_payload={"project_id": str(client.id)},
        )


# ---- the workflow -------------------------------------------------------------------------------


def workflow_stubs(calls, verdict):
    from temporalio import activity

    @activity.defn(name="ai_visibility_prepare")
    async def prepare(run_id):
        calls.append("prepare")
        return {"verdict": verdict, "questions": 2}

    @activity.defn(name="ai_answers_measure")
    async def measure(control):
        calls.append(("measure", control["stage"]))
        if control["stage"] == "aivis_t1":
            raise ApplicationError("DataForSEO is not configured.", non_retryable=True)
        return {"status": "measured"}

    @activity.defn(name="ai_visibility_ask")
    async def ask(control):
        calls.append(("ask", control["engine"], control["take"]))
        if control["engine"] == "kimi_web":
            raise ApplicationError("Unknown engine or take.", non_retryable=True)
        return {"answered": 2, "failed": 0}

    @activity.defn(name="ai_visibility_judge")
    async def judge(run_id):
        calls.append("judge")
        return {"judged": 1, "name_matched": 0}

    @activity.defn(name="ai_visibility_publish")
    async def publish(run_id):
        calls.append("publish")
        return {}

    @activity.defn(name="ai_visibility_failure")
    async def failure(argument):
        raise AssertionError("The run must not fail")

    return [prepare, measure, ask, judge, publish, failure]


@pytest.mark.parametrize("verdict", ["measure", "skip"])
async def test_the_workflow_survives_a_failed_take_or_engine_and_keeps_only_ids(verdict):
    from temporalio.testing import WorkflowEnvironment
    from temporalio.worker import Replayer, Worker

    from tin_lite.workflows import AI_VISIBILITY_ROUTE_ENGINES, AIVisibilityWorkflow

    assert set(AI_VISIBILITY_ROUTE_ENGINES) == set(av.ROUTES)
    calls = []
    async with await WorkflowEnvironment.start_time_skipping() as env:
        queue, run_id = f"aivis-{uuid4()}", str(uuid4())
        async with Worker(
            env.client,
            task_queue=queue,
            workflows=[AIVisibilityWorkflow],
            activities=workflow_stubs(calls, verdict),
        ):
            handle = await env.client.start_workflow(
                AIVisibilityWorkflow.run, run_id, id=f"{av.KEY}:{run_id}", task_queue=queue
            )
            await handle.result()
            history = await handle.fetch_history()
    await Replayer(workflows=[AIVisibilityWorkflow]).replay_workflow(history)
    assert calls[0] == "prepare" and calls[-1] == "publish"
    if verdict == "skip":
        assert calls == ["prepare", "publish"]
        return
    assert [c for c in calls if c[0] == "measure"] == [
        ("measure", "aivis_t1"),
        ("measure", "aivis_t2"),
    ]
    assert len([c for c in calls if c[0] == "ask"]) == 8
    assert calls[-2] == "judge"
