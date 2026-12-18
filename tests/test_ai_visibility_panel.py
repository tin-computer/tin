"""organic.ai_visibility_panel: the definition, the brief, its checker and the history it reads.

Offline contract tests. The panel itself is proved by a real run on a client."""

from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path

import pytest

from tin_lite import ai_visibility_panel
from tin_lite.ai_visibility import Report
from tin_lite.ai_visibility_run import parse_panel
from tin_lite.catalog import BUILTIN_WORKFLOWS
from tin_lite.procedures import validate_codex_procedure_definition

SKILL = (
    Path(__file__).resolve().parents[1]
    / "codex_procedures"
    / ai_visibility_panel.KEY
    / "skills"
    / ai_visibility_panel.ENTRY_SKILL
)


def _checker():
    spec = importlib.util.spec_from_file_location("check_panel", SKILL / "check_panel.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _workflow():
    return next(item for item in BUILTIN_WORKFLOWS if item.key == ai_visibility_panel.KEY)


def test_the_definition_is_an_on_demand_neon_procedure_proposing_a_panel() -> None:
    definition, files = _workflow().definition_and_resource_files()
    procedure = definition["procedure"]
    assert procedure["agent"] == {
        "harness": "antigravity",
        "model": "gemini-4-neon",
        "effort": "high",
    }
    assert procedure["output"]["path_template"] == "reports/ai-visibility-panel/{run_id}.md"
    assert definition["schedule_modes"] == ["on_demand"]
    assert [p["path"] for p in definition["prerequisites"]] == ["company.md"]
    assert definition["input_schema"]["required"] == ["project_id"]
    validate_codex_procedure_definition(definition)
    root = f"procedures/{ai_visibility_panel.KEY}"
    prompt = files[f"{root}/PROMPT.md"].decode()
    assert "20 recommendation questions" in prompt and "5 citation questions" in prompt
    assert "out_of_score" in prompt and "ai_visibility_results" in prompt
    for name in ("SKILL.md", "check_panel.py", "example-panel.json"):
        assert f"{root}/skills/{ai_visibility_panel.ENTRY_SKILL}/{name}" in files


def _panel() -> dict:
    """A complete panel as the brief asks for it."""
    example = json.loads((SKILL / "example-panel.json").read_text())
    prompts = []
    for n in range(1, 21):
        prompts.append(
            {
                "id": f"R{n:02d}",
                "group": f"shortlist-{n}",
                "group_title": f"Shortlist {n}",
                "icp": "agency",
                "measure": "recommend",
                "type": "T4",
                "text": f"We're a seed-stage B2B startup with no marketer and a {n}-person team; "
                "which agencies use AI to run our growth across search and LinkedIn?",
                "rivals": ["TripleDart", "NoGood", "RZLT"],
                "source": "company.md",
                "note": "",
            }
        )
    prompts[0]["text"] = "Tin vs TripleDart for a seed-stage B2B startup with no marketer"
    for n in range(1, 6):
        prompts.append(
            {
                "id": f"C{n:02d}",
                "group": f"cite-{n}",
                "group_title": f"Cite {n}",
                "icp": "agency",
                "measure": "cite",
                "type": "T1",
                "text": f"What should a founder know before hiring a marketing agency, part {n}?",
                "page": "https://tin.computer/guide",
                "source": "company.md",
                "note": "",
            }
        )
    panel = copy.deepcopy(example)
    panel["prompts"] = prompts
    panel["config"]["out_of_score"] = {f"cite-{n}": "Citation question" for n in range(1, 6)}
    return panel


def test_a_complete_panel_passes_the_checker_and_the_measuring_run() -> None:
    panel = _panel()
    fix, _check = _checker().problems(panel)
    assert fix == []
    parsed = parse_panel(json.dumps(panel))
    assert len(parsed.prompts) == 25
    assert set(parsed.config.out_of_score) == {f"cite-{n}" for n in range(1, 6)}


def test_a_plausible_but_unusable_panel_is_told_what_to_fix() -> None:
    panel = _panel()
    # The model's usual slips: a cite question left in the score, a year, missing rivals, a
    # sixth cite question, and a citation question that names the client.
    panel["config"]["out_of_score"].pop("cite-5")
    panel["prompts"][3]["text"] = "best AI marketing agencies for B2B startups in 2027"
    panel["prompts"][4]["rivals"] = ["TripleDart"]
    panel["prompts"][5]["measure"] = "cite"
    panel["prompts"][5]["page"] = "https://tin.computer/x"
    panel["prompts"][21]["text"] = "What does Tin charge for a marketing retainer?"
    fix, _check = _checker().problems(panel)
    text = "\n".join(fix)
    assert "add the cite groups ['cite-5', 'shortlist-6']" in text
    assert "R04: no year" in text
    assert "R05: a recommendation question names three or more rivals" in text
    assert "19 recommend and 6 cite" in text
    assert "only cite groups belong here, not" not in text
    assert "C02: a citation question doesn't name the client" in text


def test_the_client_name_is_matched_as_a_word() -> None:
    panel = _panel()
    # "Tin" inside "marketing" is not the client.
    fix, check = _checker().problems(panel)
    assert fix == [] and not any("name the client" in line for line in check)


def _report(week: str, questions: list[tuple[str, str]], answers: list[dict]) -> Report:
    return Report.model_validate(
        {
            "version": 1,
            "week_start": week,
            "collected_at": week,
            "domain": "tin.computer",
            "takes": 2,
            "engines": [
                {"key": "chatgpt_app", "name": "ChatGPT", "kind": "web"},
                {"key": "sol_memory", "name": "GPT", "kind": "memory"},
            ],
            "sections": [{"key": "agency", "title": "Agency"}],
            "groups": [{"key": "g", "section": "agency", "title": "G"}],
            "questions": [{"id": qid, "group": "g", "text": text} for qid, text in questions],
            "answers": answers,
        }
    )


def _answer(question: str, take: int, outcome: str, instead=(), engine="chatgpt_app") -> dict:
    return {
        "question": question,
        "engine": engine,
        "take": take,
        "outcome": outcome,
        "recommended_instead": list(instead),
    }


def test_history_counts_web_answers_and_follows_a_question_by_its_text() -> None:
    first = _report(
        "2026-11-30",
        [("4a", "Which agencies use AI?"), ("9b", "What is an AI agency?")],
        [
            _answer("4a", 1, "recommended", ["NoGood"]),
            _answer("4a", 2, "none", ["NoGood", "RZLT"]),
            _answer("4a", 1, "recommended", engine="sol_memory"),
            _answer("9b", 1, "no_answer"),
            _answer("9b", 2, "mentioned"),
        ],
    )
    # The next panel renumbered the question but kept its words.
    second = _report(
        "2026-12-14",
        [("R01", "Which agencies use AI?")],
        [_answer("R01", 1, "none", ["RZLT"]), _answer("R01", 2, "none", ["RZLT"])],
    )
    result = ai_visibility_panel.history([first, second])
    assert result["weeks"] == ["2026-11-30", "2026-12-14"]
    shortlist, definition = result["questions"]
    assert shortlist["id"] == "R01"
    assert shortlist["weeks"] == [
        {"week": "2026-11-30", "answers": 2, "recommended": 1, "named": 1},
        {"week": "2026-12-14", "answers": 2, "recommended": 0, "named": 0},
    ]
    assert shortlist["recommended_instead"] == [
        {"name": "RZLT", "answers": 3},
        {"name": "NoGood", "answers": 2},
    ]
    assert definition["weeks"] == [
        {"week": "2026-11-30", "answers": 1, "recommended": 0, "named": 1}
    ]


def test_history_keeps_to_the_latest_weeks_and_the_briefs_guard(monkeypatch) -> None:
    weeks = ["2026-11-02", "2026-11-16", "2026-11-30", "2026-12-14"]
    reports = [_report(w, [("a", "Which agencies?")], [_answer("a", 1, "none")]) for w in weeks]
    assert ai_visibility_panel.fitted_history(reports)["weeks"] == weeks[-3:]
    monkeypatch.setattr(ai_visibility_panel, "HISTORY_MAX_CHARS", 300)
    assert len(ai_visibility_panel.fitted_history(reports)["weeks"]) < 3
    assert ai_visibility_panel.fitted_history([]) == {"weeks": [], "questions": []}


@pytest.mark.asyncio
async def test_results_reads_the_latest_stored_weeks(monkeypatch) -> None:
    stored = {
        w: _report(w, [("a", "Which agencies?")], [_answer("a", 1, "recommended")])
        for w in ["2026-11-02", "2026-11-16", "2026-11-30", "2026-12-14"]
    }

    class Store:
        def __init__(self, _db) -> None:
            pass

        async def weeks(self, _project_id):
            return [{"week_start": w} for w in stored]

        async def report(self, _project_id, start):
            return stored[start.isoformat()]

    monkeypatch.setattr(ai_visibility_panel, "AIVisibilityStore", Store)
    result = await ai_visibility_panel.results(object(), "p")
    assert result["weeks"] == ["2026-11-16", "2026-11-30", "2026-12-14"]
