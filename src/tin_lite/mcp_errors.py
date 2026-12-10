"""One error boundary for every Tin MCP tool: anticipated failures reach the agent as ToolError.

The MCP SDK forwards a message to the client only for ``ToolError``; any other exception is
reported as a bare ``Error executing tool <name>`` with the text kept server-side. Tin's tool
bodies and services raise ``LookupError``, ``ValueError``, ``PermissionError`` and
``RuntimeError`` subclasses for failures the agent is meant to read and act on, so
``GuardedMCPServer`` wraps every registered tool and translates those. Programming errors
(``TypeError``, ``AttributeError``, ``AssertionError``, driver and transport errors) keep their
text on the server, and so does a provider, sandbox or Temporal ``RuntimeError`` (failures.py).

Every error an agent reads carries a code: ``forbidden``, ``not_found``, ``invalid``,
``conflict``, ``not_ready``, ``internal`` or a workflow's own. A ToolError raised without one gets
the code of the exception it came from, else one inferred from its words; a crash is logged with
its traceback and reaches the agent as ``internal`` with no detail; arguments that fail the input
schema come back as ``invalid`` naming each field.
"""

from __future__ import annotations

import functools
import inspect
import json
import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any

from mcp.server import MCPServer
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from pydantic import ValidationError

from tin_lite.failures import public_error_text

logger = logging.getLogger(__name__)

BOUNDARY_MARKER = "__tin_mcp_boundary__"
CODE = re.compile(r"^[a-z][a-z_]{1,40}: ")
INTERNAL = (
    "internal: Tin hit an unexpected error in this tool. It is logged for the Tin team; it is "
    "not your input. Tell the person, and don't repeat the same call."
)
# Words that mark an uncoded message as a missing thing rather than a bad input.
_MISSING = re.compile(r"\b(not found|no such|unavailable|does not exist|no longer)\b", re.I)

# Same order and meaning as the REST mapping in api.py: forbidden, not found, invalid input,
# conflict with current state. Anything outside these is a crash.
_PREFIXES: tuple[tuple[type[BaseException], str], ...] = (
    (PermissionError, "forbidden"),
    (LookupError, "not_found"),
    (ValueError, "invalid"),
    (RuntimeError, "conflict"),
)


def tool_error(exc: BaseException) -> ToolError | None:
    """The ToolError an agent can act on, or None when the exception is a crash."""
    if isinstance(exc, ToolError):
        return exc
    if isinstance(exc, (KeyError, IndexError)):
        return None
    diagnostic = getattr(exc, "diagnostic", None)
    if callable(diagnostic):
        return ToolError(json.dumps(diagnostic()))
    if isinstance(exc, ValidationError):
        return ToolError(f"invalid: {exc}")
    code = getattr(exc, "code", None)
    if isinstance(code, str) and code:
        return ToolError(f"{code}: {exc}")
    for cls, prefix in _PREFIXES:
        if isinstance(exc, cls):
            # Input and lookup errors help the calling agent fix its call. A RuntimeError from
            # a provider, sandbox or Temporal client describes Tin's internals instead.
            text = public_error_text(exc) if cls is RuntimeError else str(exc)
            return ToolError(f"{prefix}: {text}")
    return None


def _code_of(text: str) -> str | None:
    if CODE.match(text):
        return text.split(":", 1)[0]
    try:
        parsed = json.loads(text)
    except ValueError:
        return None
    if isinstance(parsed, dict) and isinstance(parsed.get("code"), str):
        return parsed["code"]
    return None


def coded(error: ToolError) -> ToolError:
    """The error with a code in front: its own, the code of the exception it was raised from,
    or one inferred from its words (not_found for a missing thing, else invalid)."""
    text = str(error)
    if _code_of(text) is not None:
        return error
    origin = error.__cause__ or error.__context__
    code = None
    if origin is not None and not isinstance(origin, ToolError):
        translated = tool_error(origin)
        code = _code_of(str(translated)) if translated is not None else None
    if code is None:
        code = "not_found" if _MISSING.search(text) else "invalid"
    try:
        parsed = json.loads(text)
    except ValueError:
        parsed = None
    if isinstance(parsed, dict):
        return ToolError(json.dumps({"code": code, **parsed}))
    return ToolError(f"{code}: {text}")


def guarded(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap an async tool body so every failure reaches the agent as a coded ToolError."""
    if getattr(fn, BOUNDARY_MARKER, False):
        return fn
    if not inspect.iscoroutinefunction(fn):
        raise TypeError(f"Tin MCP tools must be async: {fn.__qualname__}")

    @functools.wraps(fn)
    async def wrapper(**kwargs: Any) -> Any:
        try:
            return await fn(**kwargs)
        except ToolError as error:
            fixed = coded(error)
            if fixed is error:
                raise
            raise fixed from (error.__cause__ or error.__context__ or error)
        except Exception as exc:
            translated = tool_error(exc)
            if translated is None:
                # Same words as the SDK's own crash log, so operators' searches still match.
                logger.exception("Tool %r raised an unexpected exception", fn.__name__)
                raise ToolError(INTERNAL) from exc
            raise translated from exc

    setattr(wrapper, BOUNDARY_MARKER, True)
    return wrapper


def _field_problems(error: ValidationError) -> str:
    """Each failing argument by name, without echoing the rejected value."""
    problems = []
    for item in error.errors():
        field = ".".join(str(part) for part in item.get("loc", ())) or "arguments"
        if item.get("type") == "missing":
            problems.append(f"`{field}` is required")
        elif item.get("type") == "extra_forbidden":
            problems.append(f"`{field}` is not accepted here")
        else:
            problems.append(f"`{field}`: {item.get('msg', 'is not valid')}")
    return "; ".join(problems)


class GuardedMCPServer(MCPServer):
    """An MCPServer whose every tool runs behind ``guarded``, with coded argument errors.

    Tools only some people can use (``hide_unless``) stay out of their tools/list, so an
    agent never offers what would only come back forbidden. Calls are still refused by
    the tool itself; hiding is presentation, not the authorization boundary.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self._restricted: list[tuple[frozenset[str], Callable[[str], Awaitable[bool]]]] = []
        super().__init__(*args, **kwargs)

    def add_tool(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
        super().add_tool(guarded(fn), *args, **kwargs)

    def hide_unless(self, names: set[str], allowed: Callable[[str], Awaitable[bool]]) -> None:
        """List ``names`` only to a signed-in caller for whom ``allowed(subject)`` is true."""
        self._restricted.append((frozenset(names), allowed))

    def restricted_tool_names(self) -> frozenset[str]:
        return frozenset().union(*(names for names, _ in self._restricted))

    async def hidden_tool_names(self, subject: str | None) -> frozenset[str]:
        hidden: set[str] = set()
        for names, allowed in self._restricted:
            try:
                shown = subject is not None and await allowed(subject)
            except Exception:
                logger.warning("MCP tool visibility check failed; hiding its tools", exc_info=True)
                shown = False
            if not shown:
                hidden |= names
        return frozenset(hidden)

    async def _handle_list_tools(self, ctx: Any, params: Any) -> Any:
        result = await super()._handle_list_tools(ctx, params)
        if self._restricted:
            token = get_access_token()
            hidden = await self.hidden_tool_names(token.subject if token else None)
            result.tools = [tool for tool in result.tools if tool.name not in hidden]
        return result

    async def call_tool(self, name: str, arguments: dict[str, Any], context: Any = None) -> Any:
        try:
            return await super().call_tool(name, arguments, context)
        except UnexpectedToolError:
            raise
        except ToolError as error:
            cause = error.__cause__
            if isinstance(cause, ValidationError):
                # The SDK's schema check failed before the tool ran (a tool's own validation
                # errors arrive wrapped in its coded ToolError): name the fields plainly.
                raise ToolError(
                    f"Error executing tool {name}: invalid: {_field_problems(cause)}"
                ) from cause
            text = str(error)
            if text.startswith("Unknown tool"):
                raise ToolError(f"not_found: {text}; list the tools again") from error
            raise
