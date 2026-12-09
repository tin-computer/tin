"""Serve HTTP while the Temporal worker drains on shutdown.

Activities running in the worker call back into this same process (the Codex relay
under /internal/codex-api). If uvicorn stopped first, a deploy would cut off every
in-flight model call. On the first SIGTERM/SIGINT this server therefore keeps
accepting requests, asks the worker to stop polling and finish its activities
(bounded by the worker's graceful timeout), and only then lets uvicorn begin its
own HTTP shutdown.

A deploy starts the next release in a new app slot before this one stops
(activate_release.sh). It first sends SIGUSR1, the hand-over: the worker stops
taking work and finishes what it holds, the background loops stop, and HTTP keeps
serving until Caddy points at the new slot. The SIGTERM that follows then only
waits for that same drain before HTTP stops.
"""

from __future__ import annotations

import asyncio
import logging
import signal
from collections.abc import Awaitable, Callable
from types import FrameType

import uvicorn

logger = logging.getLogger(__name__)

Drain = Callable[[], Awaitable[None]]


class DrainingServer(uvicorn.Server):
    def __init__(
        self,
        config: uvicorn.Config,
        *,
        drain: Drain,
        drain_timeout: float,
        hand_over: Drain | None = None,
    ) -> None:
        super().__init__(config)
        self._drain = drain
        self._drain_timeout = drain_timeout
        self._hand_over = hand_over
        self._loop: asyncio.AbstractEventLoop | None = None
        self._drain_task: asyncio.Task[None] | None = None
        self._hand_over_task: asyncio.Task[None] | None = None
        self._drain_requested = False

    async def serve(self, sockets=None) -> None:  # type: ignore[no-untyped-def]
        self._loop = asyncio.get_running_loop()
        if self._hand_over is not None:
            signal.signal(signal.SIGUSR1, self.handle_hand_over)
        await super().serve(sockets)

    def handle_hand_over(self, sig: int, frame: FrameType | None) -> None:
        # A synchronous signal handler, like handle_exit: it only schedules work.
        if self._loop is None or self._loop.is_closed():
            return
        self._loop.call_soon_threadsafe(self._start_hand_over)

    def _start_hand_over(self) -> None:
        if self._hand_over is None or self._hand_over_task is not None:
            return  # one hand-over; a repeated signal changes nothing
        self._hand_over_task = asyncio.create_task(self._run_hand_over(), name="hand-over")

    async def _run_hand_over(self) -> None:
        assert self._hand_over is not None
        logger.info("Handing over: the worker finishes what it holds; HTTP keeps serving")
        try:
            await self._hand_over()
        except Exception:
            logger.exception("Hand-over failed; HTTP keeps serving")
        else:
            logger.info("Handed over: the worker has finished")

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        # Runs as a synchronous signal handler, so it only schedules work on the loop.
        if self._drain_requested and not self.should_exit:
            self._captured_signals.append(sig)
            if sig == signal.SIGINT:
                # An operator's second Ctrl-C stops waiting for the drain.
                logger.warning("Second interrupt during worker drain; stopping HTTP now")
                self.should_exit = True
            # Repeated SIGTERMs (systemd and the `uv run` parent both send one) are
            # absorbed; systemd's TimeoutStopSec is the hard bound.
            return
        if self._drain_requested or self._loop is None or self._loop.is_closed():
            super().handle_exit(sig, frame)
            return
        self._drain_requested = True
        self._captured_signals.append(sig)
        self._loop.call_soon_threadsafe(self._start_drain)

    def _start_drain(self) -> None:
        self._drain_task = asyncio.create_task(self._drain_then_exit(), name="worker-drain")

    async def _drain_then_exit(self) -> None:
        logger.info("Draining the Temporal worker before stopping HTTP")
        try:
            await asyncio.wait_for(self._drain(), timeout=self._drain_timeout)
        except TimeoutError:
            logger.error("Worker drain exceeded %ss; stopping HTTP anyway", self._drain_timeout)
        except Exception:
            logger.exception("Worker drain failed; stopping HTTP anyway")
        else:
            logger.info("Worker drained; stopping HTTP")
        finally:
            self.should_exit = True
