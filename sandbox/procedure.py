#!/usr/bin/env python3
"""Run one registered Tin procedure in its sandbox, whichever agent harness it names.

Everything here is the same for every harness: the brief, the checks on what the agent hands
back and the turns that send it back to fix them, the declared verification, the result Tin
delivers, the clean-up, the freeze and what is kept afterwards. A driver (harness_codex.py,
harness_antigravity.py) only starts its agent, reads its events and continues its conversation.
New behaviour belongs here unless it is about one harness's own protocol.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

import boundary
import procedure_brief
import procedure_result
from boundary import RunFailed
from harness import RESUME_DELAYS, Harness

# Runaway guards, not a pace: the sandbox timeout bounds the run.
MAX_FIX_TURNS = 3
UNFINISHED = (
    "Your last turn ended before it finished. Continue the job from where you are and finish "
    "with the deliverable and your summary and message."
)
FIX = (
    "Before Tin can deliver this, fix the following, then finish again. Your summary and "
    "message describe the whole deliverable, not only this fix.\n- "
)


def harness_for(context: dict[str, Any], schema: dict[str, Any]) -> Harness:
    """Codex, unless the run's pinned model contract names another harness."""
    contract = json.loads(os.environ.get("TIN_CODEX_API_CONTRACT") or "{}")
    name = contract.get("harness", "") if isinstance(contract, dict) else ""
    if name == "antigravity":
        from harness_antigravity import AntigravityHarness

        return AntigravityHarness(context, schema, contract)
    if name:
        raise RuntimeError("unsupported agent harness")
    from harness_codex import CodexHarness

    return CodexHarness(context, schema)


def check_context(context: dict[str, Any]) -> None:
    if any(not str(context.get(key, "")).strip() for key in ("workflow_key", "prompt")):
        raise RuntimeError("procedure context is incomplete")
    if not str(context.get("entry_skill", "")).strip():
        raise RuntimeError("procedure context is incomplete")
    if not isinstance(context.get("inputs", {}), dict):
        raise RuntimeError("procedure inputs are invalid")
    output = context.get("output")
    if not isinstance(output, dict):
        raise RuntimeError("procedure output contract is invalid")
    output.setdefault("kind", "project.artifact")
    if output["kind"] not in {"project.artifact", "github.pull_request"}:
        raise RuntimeError("procedure output kind is unsupported")
    if output["kind"] == "project.artifact" and not isinstance(output.get("path"), str):
        raise RuntimeError("procedure artifact path is invalid")


def diagram_review(output: dict[str, Any]):
    if output.get("validator") not in procedure_result.DIAGRAM_VALIDATORS:
        return None
    from diagram_review import DiagramReview

    return DiagramReview(boundary.STATE_DIR / str(output["path"]))


def converse(harness: Harness, brief: str, output: dict[str, Any], review=None) -> dict[str, Any]:
    """Run the agent until it hands back a complete deliverable. A turn that ended early or
    left something out goes back to the agent with what is missing."""
    fixes = resumes = 0

    def resume(cause: str = "agent_stopped") -> None:
        nonlocal resumes
        if resumes >= len(RESUME_DELAYS):
            raise RunFailed(cause, "The agent stopped before the procedure finished")
        boundary.progress("Waiting for the model service to recover, then continuing")
        time.sleep(RESUME_DELAYS[resumes])
        resumes += 1
        harness.resume(brief)

    harness.start(brief)
    while True:
        turn = harness.wait()
        if turn.stopped:
            resume(turn.cause)
            continue
        if turn.unfinished:
            missing, reply = ["The agent's turn did not finish."], UNFINISHED
        else:
            if review is not None and isinstance(turn.result, dict):
                followup = review.next_input(turn.result)
                if followup is not None:
                    harness.send(followup)
                    continue
            missing = procedure_result.problems(output, turn.result)
            if not missing:
                return turn.result
            reply = FIX + "\n- ".join(missing)
        if fixes >= MAX_FIX_TURNS:
            raise RunFailed(
                "incomplete_result", "The agent's result is incomplete: " + missing[0][:200]
            )
        fixes += 1
        try:
            harness.send(reply)
        except OSError:
            resume()


def main() -> int:
    context = boundary.load_context("TIN_PROCEDURE_CONTEXT")
    check_context(context)
    output = context["output"]
    harness = harness_for(context, procedure_result.schema(output))
    try:
        with boundary.workspace(clean=procedure_result.is_pull_request(output)):
            procedure_brief.install_skills(context)
            review = diagram_review(output)
            brief = procedure_brief.brief(context, harness)
            try:
                with boundary.heartbeat():
                    result = converse(harness, brief, output, review)
            finally:
                harness.close()
            stored = procedure_result.stored(result, output)
            if review is not None:
                sources = review.source_evidence(result.get("source_paths", []), boundary.STATE_DIR)
                stored["diagram_review"] = {**review.report, "sources": sources}
            Path(os.environ["TIN_PROCEDURE_RESULT_PATH"]).write_text(
                json.dumps(stored, separators=(",", ":")), encoding="utf-8"
            )
            for command in context.get("verification", {}).get("commands", []):
                boundary.verify(command)
    finally:
        # After the freeze, and for a failed run too.
        harness.collect_transcripts()
    boundary.collect_screenshots()
    return 0


if __name__ == "__main__":
    boundary.controller(main, "procedure")
