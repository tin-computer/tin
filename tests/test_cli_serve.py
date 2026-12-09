import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

from tin_lite import cli, serving


def test_serve_bounds_connection_drain_without_logging_oauth_urls(monkeypatch):
    app = SimpleNamespace(state=SimpleNamespace())
    monkeypatch.setitem(sys.modules, "tin_lite.main", SimpleNamespace(app=app))
    monkeypatch.setattr(
        cli, "get_settings", lambda: SimpleNamespace(worker_graceful_shutdown_seconds=300)
    )
    started = []
    monkeypatch.setattr(serving.DrainingServer, "run", lambda self: started.append(self))
    monkeypatch.setattr("sys.argv", ["tin-lite", "serve"])
    cli.main()

    (server,) = started
    assert server.config.app is app
    assert server.config.host == "0.0.0.0"  # noqa: S104
    assert server.config.port == 8000
    assert server.config.access_log is False
    assert server.config.timeout_graceful_shutdown == 20  # TIN_LITE_HTTP_DRAIN_SECONDS default
    assert server._drain_timeout == 360

    assert server._hand_over is server._drain  # SIGUSR1 drains the same way, HTTP stays

    asyncio.run(server._drain())  # before startup there is no worker to drain
    app.state.runtime = SimpleNamespace(
        worker=SimpleNamespace(shutdown=AsyncMock()),
        database=SimpleNamespace(retire_to=AsyncMock()),
    )

    async def drain_with_a_loop() -> asyncio.Task:
        # The hand-over stops the background loops before the next release starts its own.
        loop = asyncio.create_task(asyncio.Event().wait())
        app.state.background_loops = [loop]
        await server._drain()
        return loop

    loop = asyncio.run(drain_with_a_loop())
    assert loop.cancelled()
    app.state.runtime.worker.shutdown.assert_awaited_once()
    # The slot moves to a small database pool so the next release has connections left.
    app.state.runtime.database.retire_to.assert_awaited_once()
