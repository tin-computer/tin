#!/usr/bin/env python3
"""Run one turn of an interactive Tin project task on Codex.

Only normalized product facts and final messages leave this process. Raw reasoning, commands,
command output, credentials, and app-server notifications stay inside the E2B sandbox.
"""

from __future__ import annotations

import base64
import json
import os
import queue
import sys
import threading
from pathlib import Path
from typing import Any

import boundary
from boundary import RunFailed
from harness_codex import AppServer, own_thread, turn_failure

OUTPUT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "outcome": {"type": "string", "enum": ["completed", "needs_input"]},
        "summary": {"type": "string", "maxLength": 1000},
        "message": {"type": "string", "maxLength": 32000},
        "question": {"type": ["string", "null"], "maxLength": 4000},
    },
    "required": ["outcome", "summary", "message", "question"],
}


def _controls(output: queue.Queue[dict[str, Any]]) -> None:
    for line in sys.stdin:
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            output.put(value)


class Events:
    """The task's normalized events, numbered in the order the founder sees them."""

    def __init__(self) -> None:
        self.sequence = 1

    def emit(self, kind: str, message: str) -> None:
        payload = json.dumps(
            {"sequence": self.sequence, "kind": kind, "message": message},
            separators=(",", ":"),
        ).encode()
        print(f"TIN_TASK_EVENT={base64.b64encode(payload).decode()}", flush=True)
        self.sequence += 1


def _normalized_item_event(method: str, item: dict[str, Any]) -> tuple[str, str] | None:
    item_type = str(item.get("type", ""))
    normalized = "".join(
        f"_{char.lower()}" if char.isupper() else char for char in item_type
    ).lstrip("_")
    if normalized in {"reasoning", "agent_message", "message"}:
        return None
    completed = method == "item/completed"
    if normalized in {"web_search", "web_search_call"}:
        return (
            ("web_search_completed", "Searched the web.")
            if completed
            else ("web_search_started", "Searching the web.")
        )
    if normalized in {"command_execution", "local_shell_call", "command"}:
        if not completed:
            return "project_command_started", "Working in the project workspace."
        failed = item.get("status") == "failed" or (
            isinstance(item.get("exitCode", item.get("exit_code")), int)
            and item.get("exitCode", item.get("exit_code")) != 0
        )
        return (
            ("project_command_failed", "A project command failed; Codex is adapting.")
            if failed
            else ("project_command_completed", "Completed a project command.")
        )
    if normalized == "file_change":
        if not completed:
            return "file_change_started", "Preparing project file changes."
        changes = item.get("changes")
        count = len(changes) if isinstance(changes, list) else 0
        noun = "file" if count == 1 else "files"
        return "file_change_completed", f"Updated {count or 'project'} {noun}."
    if normalized in {"mcp_tool_call", "dynamic_tool_call"}:
        return (
            ("project_tool_completed", "Finished using a project tool.")
            if completed
            else ("project_tool_started", "Using a project tool.")
        )
    if normalized in {"context_compaction", "context_compacted"} and completed:
        return "context_refreshed", "Refreshed the task context."
    if completed and normalized:
        return "task_step_completed", "Completed a task step."
    return None


def brief(context: dict[str, Any]) -> str:
    instruction = str(context.get("instruction", "")).strip()
    transcript = context.get("transcript", [])
    if not instruction:
        raise RuntimeError("task instruction is missing")
    transcript_text = "\n".join(
        f"{str(item.get('source', 'unknown')).upper()}: {str(item.get('content', '')).strip()}"
        for item in transcript
        if isinstance(item, dict) and str(item.get("content", "")).strip()
    )
    prompt = (
        "You are executing one bounded Tin project task inside an isolated E2B workspace. "
        "Inspect the project before acting. You may use web search. Work only inside the current "
        "repository. If this checkout contains an earlier task checkpoint, compare it with the "
        f"latest origin/{os.environ['TIN_CANONICAL_BRANCH']} and reconcile the latest canonical "
        "project state before finalizing revised changes. Preserve the founder's reviewed intent. "
        "Do not expose secrets, hidden reasoning, raw terminal output, or sandbox "
        "details. If a material product choice is truly required, stop and ask one concise "
        "question. Otherwise complete the task. Your final structured message must summarize the "
        "outcome for the founder; Tin independently detects and reviews file changes before they "
        "reach canonical project state.\n\n"
        f"TASK:\n{instruction}"
    )
    if transcript_text:
        prompt += f"\n\nTASK TRANSCRIPT:\n{transcript_text}"
    return prompt


FORCED = {
    "pause": {
        "outcome": "paused",
        "summary": "Saved the current task checkpoint.",
        "message": "The task is paused at a saved checkpoint.",
        "question": None,
    },
    "stop": {
        "outcome": "stopped",
        "summary": "Stopped by the founder.",
        "message": "The task was stopped. No changes were applied.",
        "question": None,
    },
}


def run_turn(server: AppServer, text: str) -> dict[str, Any]:
    """One task turn, steered, paused or stopped by the founder's messages while it runs."""
    controls: queue.Queue[dict[str, Any]] = queue.Queue()
    threading.Thread(target=_controls, args=(controls,), daemon=True).start()
    events = Events()
    forced: str | None = None
    last = ""
    steers: dict[int, str] = {}
    server.open(
        "The E2B container is the external security boundary. Never access paths outside the "
        "current project workspace."
    )
    turn_id = server.turn(text, OUTPUT_SCHEMA)
    events.emit("turn_started", "Codex started the task turn.")
    while True:
        try:
            control = controls.get_nowait()
        except queue.Empty:
            control = {}
        kind = control.get("type")
        if kind == "steer" and forced is None:
            if content := str(control.get("content", "")).strip():
                number = server.notify(
                    "turn/steer",
                    {
                        "threadId": server.thread_id,
                        "expectedTurnId": turn_id,
                        "input": [{"type": "text", "text": content}],
                    },
                )
                if entry_id := str(control.get("entry_id", "")):
                    steers[number] = entry_id
        elif kind in FORCED and forced is None:
            forced = kind
            server.interrupt(turn_id)

        try:
            message = server.event(0.2)
        except queue.Empty:
            continue
        if message is None:
            raise RunFailed("agent_stopped", "Codex app-server stopped before the task finished")
        if message.get("id") in steers:
            entry_id = steers.pop(message["id"])
            if "error" not in message:
                print(f"TIN_TASK_STEERED={entry_id}", flush=True)
            continue
        method, params = message.get("method"), message.get("params")
        if not isinstance(params, dict) or not own_thread(params, server.thread_id):
            continue
        item = params.get("item")
        if method in {"item/started", "item/completed"} and isinstance(item, dict):
            if event := _normalized_item_event(method, item):
                events.emit(*event)
            if method == "item/completed" and item.get("type") == "agentMessage":
                last = str(item.get("text", ""))
        elif method == "turn/completed":
            turn = params.get("turn")
            status = turn.get("status") if isinstance(turn, dict) else None
            if forced is None and status != "completed":
                raise turn_failure(turn)
            events.emit("turn_completed", "Finished the Codex turn. Saving the result.")
            return FORCED[forced] if forced else _task_result(json.loads(last))


def _task_result(result):
    """Codex's final task message as Tin's result; a question-less pause asks a plain one."""
    if not isinstance(result, dict) or result.get("outcome") not in {"completed", "needs_input"}:
        raise RuntimeError("Codex returned an invalid task outcome")
    if result["outcome"] == "needs_input" and not (result.get("question") or "").strip():
        # Ask rather than lose the turn: the founder can still answer or stop.
        result["question"] = "How should I continue?"
    return result


def main() -> int:
    text = brief(boundary.load_context("TIN_TASK_CONTEXT"))
    with boundary.workspace(clean=False):
        server = AppServer("tin-lite", ("features.multi_agent=false", "agents.enabled=false"))
        try:
            result = run_turn(server, text)
        finally:
            server.close()
        Path(os.environ["TIN_TASK_RESULT_PATH"]).write_text(
            json.dumps(result, separators=(",", ":")), encoding="utf-8"
        )
    return 0


if __name__ == "__main__":
    # Errors are authored without model output, command output, credentials or request payloads,
    # so the stage can be diagnosed without leaking data.
    boundary.controller(main, "task")
