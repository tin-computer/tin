"""What a procedure's agent hands back: the shape it is asked for, what is missing from it, and
the result Tin stores. The same for every agent harness."""

from __future__ import annotations

from typing import Any

import boundary

SUMMARY_MAX, MESSAGE_MAX, TITLE_MAX, BODY_MAX = 1000, 32000, 200, 20000
DIAGRAM_VALIDATORS = frozenset(
    {"tin-diagram.reviewed.v1", "tin-diagram.branded.v1", "tin-diagram.branded.v2"}
)


def _extend(schema: dict[str, Any], properties: dict[str, Any]) -> dict[str, Any]:
    return {
        **schema,
        "properties": {**schema["properties"], **properties},
        "required": [*schema["required"], *properties],
    }


OUTPUT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "summary": {"type": "string", "maxLength": SUMMARY_MAX},
        "message": {"type": "string", "maxLength": MESSAGE_MAX},
    },
    "required": ["summary", "message"],
}
PULL_REQUEST_OUTPUT_SCHEMA = _extend(
    OUTPUT_SCHEMA,
    {
        "title": {"type": "string", "maxLength": TITLE_MAX},
        "body": {"type": "string", "maxLength": BODY_MAX},
    },
)
NO_CHANGE_OUTPUT_SCHEMA = _extend(
    PULL_REQUEST_OUTPUT_SCHEMA,
    {"outcome": {"type": "string", "enum": ["patch", "no_change"]}},
)
REPAIR_OUTPUT_SCHEMA = _extend(
    NO_CHANGE_OUTPUT_SCHEMA,
    {"reason": {"type": "string", "enum": ["", "no_safe_patch"]}},
)
DIAGRAM_OUTPUT_SCHEMA = _extend(
    OUTPUT_SCHEMA,
    {
        "accepted": {"type": "boolean"},
        "inspected_sha256": {"type": "string"},
        "source_paths": {"type": "array", "items": {"type": "string"}, "maxItems": 12},
    },
)


def is_pull_request(output: dict[str, Any]) -> bool:
    return output.get("kind") == "github.pull_request"


def schema(output: dict[str, Any]) -> dict[str, Any]:
    if is_pull_request(output):
        if output.get("repair_policy"):
            return REPAIR_OUTPUT_SCHEMA
        if output.get("allow_no_change"):
            return NO_CHANGE_OUTPUT_SCHEMA
        return PULL_REQUEST_OUTPUT_SCHEMA
    if output.get("validator") in DIAGRAM_VALIDATORS:
        return DIAGRAM_OUTPUT_SCHEMA
    return OUTPUT_SCHEMA


def _pull_request_text(result: dict[str, Any], output: dict[str, Any]) -> tuple[Any, Any]:
    """The pull request's title and body. A no_change outcome opens no pull request, so it
    needs no title of its own: its summary and message stand in."""
    title, body = result.get("title"), result.get("body")
    if (output.get("repair_policy") or output.get("allow_no_change")) and result.get(
        "outcome"
    ) == "no_change":
        if not isinstance(title, str) or not title.strip():
            title = result.get("summary")
        if not isinstance(body, str) or not body.strip():
            body = result.get("message")
    return title, body


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def result_text(result: dict[str, Any], output: dict[str, Any]) -> tuple[str, str, str, str]:
    """Summary, message, pull-request title and body, each filled from the others when the
    model left it empty. The run already paid for its work; an empty note for the founder or
    an empty PR title never discards a finished patch. Only a result with no text at all
    has no summary."""
    title, body = (_text(value) for value in _pull_request_text(result, output))
    summary, message = _text(result.get("summary")), _text(result.get("message"))
    summary = summary or title or message[:SUMMARY_MAX] or body[:SUMMARY_MAX]
    message = message or body or summary
    if is_pull_request(output) or "title" in result or "body" in result:
        title = title or summary[:TITLE_MAX]
        body = body or message
    return summary, message, title, body


def _declared_files(output: dict[str, Any]) -> list[tuple[str, int | None]]:
    files = [(str(output["path"]), output.get("max_bytes"))]
    if output.get("companion_path"):
        files.append((str(output["companion_path"]), output.get("companion_max_bytes") or 24_000))
    return files


def problems(output: dict[str, Any], result: object) -> list[str]:
    """What is missing from a finished turn, in words the agent can act on."""
    if not isinstance(result, dict):
        return ["Your final reply had no summary and message."]
    found = []
    summary, _message, title, body = result_text(result, output)
    if not summary:
        found.append("Your final reply has no `summary`.")
    if is_pull_request(output):
        if not title or not body:
            found.append("Your final reply needs a pull-request `title` and `body`.")
        return found
    for index, (relative, limit) in enumerate(_declared_files(output)):
        path = boundary.STATE_DIR / relative
        size = boundary.output_size(path)
        if size == 0 and index == 0 and boundary.STATE_DIR != boundary.WORKSPACE:
            # Written beside the repository snapshot instead: run_procedure.sh moves it over.
            size = boundary.output_size(boundary.WORKSPACE / relative)
        if size is None:
            continue  # Tin could not look; run_procedure.sh checks the file again.
        if size == 0:
            found.append(f"`{path}` does not exist or is empty; write the deliverable there.")
        elif limit is not None and size > int(limit):
            found.append(f"`{path}` is {size} bytes; it must be at most {limit} bytes.")
    return found


def stored(result: dict[str, Any], output: dict[str, Any]) -> dict[str, Any]:
    """The result Tin delivers. An outcome outside its list becomes the nearest valid one: a
    check on model output never discards work the run already paid for."""
    summary, message, title, body = result_text(result, output)
    value: dict[str, Any] = {"summary": summary[:SUMMARY_MAX], "message": message[:MESSAGE_MAX]}
    if not is_pull_request(output):
        return value
    value.update({"title": title[:TITLE_MAX], "body": body[:BODY_MAX]})
    if output.get("repair_policy") or output.get("allow_no_change"):
        unchanged = result.get("outcome") == "no_change"
        value["outcome"] = "no_change" if unchanged else "patch"
        if output.get("repair_policy"):
            value["reason"] = "no_safe_patch" if unchanged else ""
    return value
