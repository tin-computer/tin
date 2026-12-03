"""intel.sources_seed: the definition, its bounded run tools and the brief its agent follows.

Offline contract tests. The sources themselves are proved by a real run on a client."""

from __future__ import annotations

import pytest

from tin_lite import intel_sources_seed
from tin_lite.catalog import BUILTIN_WORKFLOWS
from tin_lite.domain import CODEX_PROCEDURE_EXECUTOR
from tin_lite.procedures import validate_codex_procedure_definition


def _workflow():
    return next(item for item in BUILTIN_WORKFLOWS if item.key == intel_sources_seed.KEY)


def _definition() -> dict:
    definition, _files = _workflow().definition_and_resource_files()
    return definition


def test_the_definition_is_an_on_demand_neon_procedure_with_bounded_tools() -> None:
    definition = _definition()
    procedure = definition["procedure"]
    assert procedure["agent"] == {
        "harness": "antigravity",
        "model": "gemini-4-neon",
        "effort": "high",
    }
    assert procedure["intel_sources"] == {"max_probes": intel_sources_seed.MAX_PROBES}
    assert procedure["x_search"] == {"max_searches": intel_sources_seed.MAX_X_SEARCHES}
    assert procedure["output"]["path_template"] == "reports/intel-sources/{run_id}.md"
    assert definition["schedule_modes"] == ["on_demand"]
    assert [p["path"] for p in definition["prerequisites"]] == ["company.md"]
    assert definition["input_schema"]["required"] == ["project_id", "direction"]
    validate_codex_procedure_definition(definition)


def test_the_brief_names_the_tools_the_bar_and_the_one_seeding() -> None:
    _definition_, files = _workflow().definition_and_resource_files()
    root = f"procedures/{intel_sources_seed.KEY}"
    prompt = files[f"{root}/PROMPT.md"].decode()
    skill = files[f"{root}/skills/intel-sources/SKILL.md"].decode()
    assert "subagent" in prompt and "Blocked from Tin's servers" in prompt
    assert "seed_x_list" in prompt and "never more than 119" in prompt
    assert "| Tin (AI-native services" in prompt
    for tool in ("check_sources", "search_x", "seed_x_list", "read_client_slack"):
        assert f"### {tool}(" in skill
    # The examples the skill points at ship with it.
    assert f"{root}/skills/intel-sources/example-rss.json" in files
    assert f"{root}/skills/intel-sources/example-hn-reddit.json" in files


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"intel_sources": {"max_probes": 0}}, "max_probes"),
        ({"intel_sources": {"max_probes": 401}}, "max_probes"),
        ({"intel_sources": {"max_probes": True}}, "max_probes"),
        ({"intel_sources": {"probes": 3}}, "max_probes"),
        ({"agent": None}, "Antigravity"),
    ],
)
def test_source_checks_are_bounded_and_for_antigravity_procedures(change, message) -> None:
    definition = _definition()
    procedure = dict(definition["procedure"])
    for key, value in change.items():
        if value is None:
            procedure.pop(key)
        else:
            procedure[key] = value
    with pytest.raises(ValueError, match=message):
        validate_codex_procedure_definition(
            {"key": definition["key"], "executor": CODEX_PROCEDURE_EXECUTOR, "procedure": procedure}
        )
