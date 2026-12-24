"""What procedure.py needs from an agent harness, and nothing more."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

# Pauses before each restart of an agent that lost its model connection. Its conversation is
# kept, so a provider outage of several minutes costs the run time, not its work. The relay
# caps how many unanswered requests a run may buy again, whatever is left here.
RESUME_DELAYS = (30, 60, 120, 240, 300)
RESUME_NOTE = (
    "Your session stopped because Tin's model connection failed for a while, and has been "
    "restarted. Continue the job from where you are and finish with the deliverable and your "
    "summary and message."
)


@dataclass(frozen=True)
class Turn:
    """How a turn ended: with a result, stopped with its agent, or cut short (`unfinished`).
    `cause` names a stop the run could not come back from."""

    result: Any = None
    stopped: bool = False
    unfinished: bool = False
    cause: str = "agent_stopped"


class Harness(Protocol):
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
