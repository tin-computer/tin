"""What procedure.py needs from an agent harness, and nothing more."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol


@dataclass(frozen=True)
class Turn:
    """How a turn ended: with a result, stopped with its agent, or cut short (`unfinished`)."""

    result: Any = None
    stopped: bool = False
    unfinished: bool = False


class Harness(Protocol):
    # Pauses before each restart of an agent that stopped; none when it can't be continued.
    RESUME_DELAYS: tuple[int, ...]

    # The parts of the brief only this harness needs.
    def opening(self, context: dict[str, Any], skills: dict[str, Path]) -> str: ...
    def tools(self, context: dict[str, Any]) -> list[str]: ...
    def closing(self) -> str: ...

    # The conversation. send raises OSError when the agent is gone.
    def start(self, brief: str) -> None: ...
    def send(self, content: Any) -> None: ...
    def wait(self) -> Turn: ...
    def resume(self, brief: str) -> None: ...
    def close(self) -> None: ...

    def collect_transcripts(self) -> None: ...
