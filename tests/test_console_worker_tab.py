"""The console worker carries on in a new tab when a console's tab crashes: a crashed tab fails
every later load, so reusing it kept the worker silent until someone restarted it."""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

import pytest

WORKER = Path(__file__).parents[1] / "infra/console-worker/worker.py"


@pytest.fixture
def worker(monkeypatch):
    # The worker's own dependency, not Tin's; the fake tabs below stand in for it.
    api = types.ModuleType("playwright.async_api")
    api.BrowserContext = api.Page = api.async_playwright = object
    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.async_api", api)
    spec = importlib.util.spec_from_file_location("console_worker", WORKER)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "console_worker", module)
    spec.loader.exec_module(module)
    return module


class Browser:
    def __init__(self):
        self.tabs = []

    async def new_page(self):
        self.tabs.append(Tab(self))
        return self.tabs[-1]


class Tab:
    def __init__(self, context):
        self.context = context
        self.dead = self.closed = False
        self.loads = 0

    def on(self, event, handler):
        assert event == "crash"
        self.handler = handler

    def crash(self):
        self.dead = True
        self.handler(self)

    async def goto(self, _url, **_):
        if self.dead:
            raise RuntimeError("Page.goto: Page crashed")
        self.loads += 1

    async def wait_for_timeout(self, _ms):
        pass

    async def close(self):
        self.closed = True


async def test_a_crashed_tab_is_replaced(worker):
    browser = Browser()
    console = worker.Console(await browser.new_page(), "chatgpt")
    await console.open()
    # More than once: the new tab is watched too.
    for crashes in (1, 2):
        console.page.crash()
        assert console.crashed
        await console.open()
        assert not console.crashed and len(browser.tabs) == crashes + 1
        assert browser.tabs[-2].closed and console.page is browser.tabs[-1]
    await console.open()
    assert len(browser.tabs) == 3 and console.page.loads == 2  # a healthy tab is kept
