"""The intel judge contract: only Antigravity, isolated, one Markdown file, no other run tools."""

from __future__ import annotations

import copy

import pytest

from tin_lite.catalog import BUILTIN_WORKFLOWS
from tin_lite.procedures import (
    INTEL_NOTES_VALIDATOR,
    settle_procedure_artifact,
    validate_codex_procedure_definition,
    validate_intel_markdown,
)


def world_judge():
    found = next(b for b in BUILTIN_WORKFLOWS if b.key == "intel.world_judge")
    definition, _files = found.definition_and_resource_files()
    return definition


def test_the_world_judge_is_an_isolated_antigravity_procedure():
    definition = world_judge()
    spec = validate_codex_procedure_definition(definition)
    assert spec.intel_scope == "world"
    assert spec.agent.harness == "antigravity" and spec.agent.model == "gemini-4-neon"
    assert spec.sandbox.isolated and spec.sandbox.timeout_seconds == 3600
    assert spec.output_path_template == "intel/world/runs/{run_folder}/NOTES.md"
    assert spec.output_validator == INTEL_NOTES_VALIDATOR and spec.output_max_bytes == 20_000
    assert definition["public_discovery"] is False
    assert definition["input_schema"]["required"] == ["project_id", "parent_run_id", "scope", "day"]


# E2B answers "400: Timeout cannot be greater than 1 hours" when a sandbox asks for more
# (staging, 2026-11-25: the world judge at 5,400 s never started).
E2B_MAX_SANDBOX_SECONDS = 3600


def test_no_builtin_procedure_asks_e2b_for_more_than_an_hour():
    for builtin in BUILTIN_WORKFLOWS:
        if builtin.procedure is None:
            continue
        definition, _files = builtin.definition_and_resource_files()
        spec = validate_codex_procedure_definition(definition)
        assert spec.sandbox.timeout_seconds <= E2B_MAX_SANDBOX_SECONDS, builtin.key


def changed(edit):
    definition = copy.deepcopy(world_judge())
    edit(definition, definition["procedure"])
    return definition


@pytest.mark.parametrize(
    "edit, said",
    [
        (lambda d, p: p.pop("agent"), "Antigravity"),
        (lambda d, p: p.update(intel={"scope": "client"}), "intel.client_judge"),
        (lambda d, p: p.update(intel={"scope": "elsewhere"}), "scope"),
        (lambda d, p: p.update(intel={"scope": "world", "extra": 1}), "scope"),
        (lambda d, p: d.update(key="intel.other"), "prompt path"),
        (lambda d, p: p.pop("intel"), "belong to an intel judge"),
        (lambda d, p: p["output"].update(max_bytes=200_000), "bounded Markdown"),
        (lambda d, p: p["output"].update(path_template="reports/{run_id}.md"), "run-owned"),
        (
            lambda d, p: p.update(identity={"create": True}),
            "Codex only",
        ),
        (
            lambda d, p: p.update(
                sandbox={"profile": "studio", "timeout_seconds": 5400, "egress": "fenced"}
            ),
            "fenced default or isolated",
        ),
    ],
)
def test_anything_else_is_refused(edit, said):
    with pytest.raises(ValueError, match=said):
        validate_codex_procedure_definition(changed(edit))


def test_services_are_refused_on_a_judge():
    definition = changed(
        lambda d, p: (
            p.update(services=[{"alias": "x", "provider_key": "workspace.google"}]),
            d.update(
                integration_requirements=[
                    {"provider_key": "workspace.google", "capabilities": ["gmail.messages.read"]}
                ]
            ),
        )
    )
    with pytest.raises(ValueError):
        validate_codex_procedure_definition(definition)


def test_the_judges_markdown_check_is_lenient():
    validate_intel_markdown(
        b"- Wires dominated by the Nvidia story.\n- FT was empty.", limit=20_000
    )
    validate_intel_markdown("Türkçe kaynaklar boştu.".encode(), limit=20_000)
    for content in (b"", b"   \n", b"x" * 20_001):
        with pytest.raises(ValueError):
            validate_intel_markdown(content, limit=20_000)
    with pytest.raises(ValueError, match="credential"):
        validate_intel_markdown(
            b"The grant was Bearer abcdefghijklmnopqrstuvwxyz0123", limit=20_000
        )


def test_a_credential_shape_is_redacted_from_the_judges_markdown_not_refused():
    """Prod 2026-12-03: the judge cited a news link whose view_token was JWT-shaped, and the
    credential check failed an hour of paid judge work. Tin keeps the report without it."""
    spec = validate_codex_procedure_definition(world_judge())
    link = (
        "https://www.theverge.com/tech/1048699/instagram-ai?view_token="
        "eyJhbGciOiJIUzI1NiJ9.eyJpZCI6IjEyMzQ1Njc4OTAifQ.c2lnbmF0dXJlc2lnbmF0dXJl"
    )
    content = f"- Meta expanded its AI labels ([The Verge]({link})).\n".encode()
    settled = settle_procedure_artifact(content, spec=spec, base=None)
    assert b"eyJ" not in settled and b"view_token=[redacted]" in settled
    assert settled.startswith(b"- Meta expanded its AI labels")
    validate_intel_markdown(settled, limit=20_000)
    clean = b"- Nothing secret here."
    assert settle_procedure_artifact(clean, spec=spec, base=None) is clean


def test_the_client_judges_brief_example_reports_and_never_suggests():
    """Staging 2026-11-25: the skill's own example modelled a page suggestion, and Databasin's
    brief copied it ("Worth refreshing our ... comparison page"). The example passes Tin's
    brief check with no warning, and the rules no longer hold a suggestion up as good style."""
    import json
    import re
    from pathlib import Path

    from tin_lite import intel_brief

    root = Path(__file__).resolve().parents[1] / "codex_procedures" / "intel.client_judge"
    skill = (root / "skills" / "client-intel" / "SKILL.md").read_text()
    example = json.loads(re.search(r"Example, for[^\n]*\n\n```json\n(.*?)\n```", skill, re.S)[1])
    links = intel_brief.LinkIndex(
        re.findall(r"\]\((https://[^)]+)\)", json.dumps(example).replace("\\/", "/"))
    )
    _kept, warnings = intel_brief.validate(intel_brief.CLIENT_SCHEMA, example, links=links)
    assert warnings == []
    # The old rule held the suggestion up as the right way to write.
    assert '"Worth refreshing our pricing page", never' not in skill


def world_judge_texts() -> tuple[dict, str, str]:
    found = next(b for b in BUILTIN_WORKFLOWS if b.key == "intel.world_judge")
    definition, files = found.definition_and_resource_files()

    def text(path: str) -> str:
        value = files[path]
        return " ".join((value.decode() if isinstance(value, bytes) else value).split())

    return (
        definition,
        text("procedures/intel.world_judge/PROMPT.md"),
        text("procedures/intel.world_judge/skills/world-stories/SKILL.md"),
    )


def test_the_world_judge_weights_the_day_toward_tech_and_hacker_news():
    """Review 2026-11-27: the 11-26 brief left out HN's #1 story (1,219 points) for a parade
    postponement, and 11-27 ran Altria and the ECB over GPT-6.2 limits and Google's MCP servers."""
    definition, prompt, skill = world_judge_texts()
    assert definition["version"] == "1.1.0"
    assert "about 300 or more" in prompt and "is a story, usually a high one" in prompt
    assert "the biggest Hacker News stories that are real news belong in it" in prompt
    assert "tobacco" in prompt and "unless one of those dominates the day" in prompt
    assert "several hundred points that is real news counts" in skill
    # Its section order rules are kept.
    assert "`tech_ai`, `business`, `culture` (entertainment, gaming, internet culture)" in skill


def test_the_world_judge_writes_stories_from_json_in_short_turns():
    _definition, prompt, skill = world_judge_texts()
    assert "intel story put --json" in prompt and "intel story put --json" in skill
    assert '--summary "' not in skill
    assert "files of at most six" in prompt


def test_the_world_feed_runs_before_the_earliest_client_brief_without_the_guardian():
    import json
    from pathlib import Path

    from tin_lite import intel_world

    assert intel_world.SCHEDULE_TIME == "05:00"
    config = json.loads(
        (Path(intel_world.__file__).parent / "intel_sources" / "world.json").read_text()
    )
    guardian = [s for s in config["sources"] if s["id"].startswith("guardian_")]
    assert guardian and all(s.get("enabled") is False for s in guardian)


async def test_a_redacted_judge_report_can_be_staged_at_its_own_path():
    """Prod 2026-12-03, after the redaction fix: Tin staged the redacted report as its own
    checkpoint, but staging accepted only a memory index, so the brief failed with "invalid
    native output checkpoint". A judge's run-owned file stages; any other path still doesn't."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from uuid import uuid4

    from tin_lite.code_storage import CodeStorage
    from tin_lite.domain import CODEX_PROCEDURE_EXECUTOR

    storage = object.__new__(CodeStorage)
    storage.procedure_checkpoint_revision = AsyncMock(return_value=None)
    builder = SimpleNamespace(send=AsyncMock(return_value={"commit_sha": "c" * 40}))
    builder.add_file = lambda *args: builder
    storage.get_repo = AsyncMock(return_value=SimpleNamespace(create_commit=lambda **_: builder))
    args = dict(
        repo_id="project",
        branch="main",
        run_id=str(uuid4()),
        generation=0,
        content=b"- A story.\n",
        executor=CODEX_PROCEDURE_EXECUTOR,
    )
    for path in (
        "intel/runs/2026-12-03-b789069c/report.md",
        "intel/world/runs/2026-12-03-8f2c5d38/NOTES.md",
    ):
        assert await storage.stage_native_output(path=path, **args)
    for path in (
        "intel/runs/../company.md/report.md",
        "intel/runs/2026-12-03-b789069c/other.md",
        "company.md",
    ):
        with pytest.raises(ValueError, match="invalid native output"):
            await storage.stage_native_output(path=path, **args)
    with pytest.raises(ValueError, match="invalid native output"):
        await storage.stage_native_output(
            path="intel/world/runs/x/NOTES.md", **{**args, "content": b"x" * 20_001}
        )
