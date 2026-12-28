"""The Search Console worker's sign-in window closes itself once the person is signed in, so a
window left open no longer keeps the worker stopped."""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import types
from pathlib import Path

import pytest

INDEXER = Path(__file__).parents[1] / "infra/gsc-indexer/indexer.py"
SIGNED_IN = '0x200002 "Overview - Google Chrome": ("google-chrome" "Google-chrome") 1050x880'
SIGNING_IN = '0x200002 "Sign in - Google Accounts - Google Chrome": ("google-chrome") 1050x880'


@pytest.fixture
def indexer(monkeypatch):
    # The worker's own dependency, not Tin's; the sign-in never uses it.
    api = types.ModuleType("playwright.async_api")
    api.BrowserContext = api.Page = api.async_playwright = object
    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.async_api", api)
    spec = importlib.util.spec_from_file_location("gsc_indexer", INDEXER)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "gsc_indexer", module)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "WINDOW_POLL_SECONDS", 0.01)
    return module


class Chrome:
    def __init__(self):
        self.closed = asyncio.Event()
        self.terminated = False

    async def wait(self) -> int:
        await self.closed.wait()
        return 0

    def terminate(self) -> None:
        self.terminated = True
        self.closed.set()


def _run(indexer, monkeypatch, titles: list[str], *, person_closes: bool) -> tuple[Chrome, int]:
    """Sign in while the display shows `titles` in turn; returns Chrome and the reads made."""

    async def scenario():
        chrome = Chrome()
        reads = 0

        async def start(*args, **kwargs):
            return chrome

        async def window_titles() -> str:
            nonlocal reads
            reads += 1
            if reads >= len(titles) and person_closes:
                chrome.closed.set()
            return titles[min(reads, len(titles)) - 1]

        monkeypatch.setattr(indexer.asyncio, "create_subprocess_exec", start)
        monkeypatch.setattr(indexer, "_window_titles", window_titles)
        assert await asyncio.wait_for(indexer.signin(), 5) == 0
        return chrome, reads

    return asyncio.run(scenario())


def test_the_window_closes_itself_after_the_sign_in(indexer, monkeypatch):
    chrome, reads = _run(
        indexer, monkeypatch, [SIGNING_IN, SIGNED_IN, SIGNED_IN], person_closes=False
    )
    assert chrome.terminated
    assert reads == 3


@pytest.mark.parametrize(
    "titles",
    [
        [SIGNING_IN] * 4,
        # The page only passed by, then Google asked for something else.
        [SIGNED_IN, SIGNING_IN, SIGNED_IN, SIGNING_IN],
        # The titles can't be read on this machine.
        [""] * 4,
    ],
)
def test_the_window_stays_open_until_the_person_is_signed_in(indexer, monkeypatch, titles):
    chrome, _ = _run(indexer, monkeypatch, titles, person_closes=True)
    assert not chrome.terminated
