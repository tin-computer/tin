# /// script
# requires-python = ">=3.12"
# dependencies = ["httpx>=0.28,<1", "playwright>=1.50,<2"]
# ///
"""Tin's Search Console worker: asks Google to index pages Tin queued.

Search Console's Request indexing button has no API, so this drives the real page in a Chrome
that an operator signed in to once (see README.md). The worker starts that Chrome itself and
talks to it over a pipe: no debugging port is open, so nothing else on the machine can drive
the Google account through it. It pulls one queued page at a time from Tin
(`/api/search-indexing/worker/*`), inspects it in Search Console, clicks Request indexing and
reports what Search Console said. It never holds a Tin credential beyond its own bearer secret
and never sends Google's cookies anywhere.

    uv run infra/gsc-indexer/indexer.py run       # the loop
    uv run infra/gsc-indexer/indexer.py signin    # a plain Chrome on the profile, for a person
                                                  # to sign in; closes it once Search Console
                                                  # opens, or returns when they close it
    uv run infra/gsc-indexer/indexer.py check     # is the browser signed in, as whom
    uv run infra/gsc-indexer/indexer.py try sc-domain:example.com https://example.com/page
                                                  # one request (skipped if already on Google),
                                                  # printed, nothing reported

Environment: TIN_URL (https://app.tin.computer), TIN_WORKER_TOKEN_FILE (the bearer secret,
TIN_LITE_SEARCH_INDEXING_WORKER_TOKEN on Tin), CHROME_PROFILE (the Chrome user-data directory,
~/.config/gsc-indexer/chrome-profile), DISPLAY (Chrome runs headed: Google refuses headless
sessions), SHOTS_DIR (screenshots of failures; optional).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import httpx
from playwright.async_api import BrowserContext, Page, async_playwright

GSC = "https://search.google.com/search-console"
POLL_SECONDS = 20
IDLE_CHECK_SECONDS = 600
INSPECT_TIMEOUT_MS = 120_000
LIVE_TEST_SECONDS = 240
# Between two requests, like a person working down a list rather than a script.
PAUSE_SECONDS = 8
# How the sign-in window is watched: a person's Chrome can't be driven, but its title can be
# read. "Overview" is the page Search Console opens only for a signed-in account.
SIGNED_IN_WINDOW = '"Overview - Google Chrome"'
WINDOW_POLL_SECONDS = 5
NO_ACCESS = ("don't have access", "do not have access", "don't have permission")
# Search Console's transient refusal of a request; Tin's row ends failed with these words and
# the page can be asked for again.
GOOGLE_ERRORS = ("something went wrong", "had a problem submitting", "try again later")

log = logging.getLogger("gsc-indexer")


class SignedOut(Exception):
    """The browser's Google session is gone; a person has to sign in again."""


@dataclass
class Result:
    outcome: str
    verdict: str | None = None
    detail: str | None = None


def _lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip()]


def _verdict(text: str) -> str | None:
    found = [
        line for line in _lines(text) if re.match(r"URL is (?:not )?(?:on|unknown to) Google", line)
    ]
    return found[0] if found else None


async def _open_property(page: Page, prop: str) -> None:
    await page.goto(
        f"{GSC}?resource_id={quote(prop, safe='')}&hl=en", wait_until="domcontentloaded"
    )
    box = page.locator('input[aria-label^="Inspect any URL"]').first
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        url = page.url
        if "accounts.google.com" in url or "/search-console/about" in url:
            raise SignedOut("Search Console sent the browser to sign in")
        if await box.count() and await box.is_visible():
            return
        body = (await page.inner_text("body")).lower()
        if any(
            words in body
            for words in ("don't have access", "do not have access", "don't have permission")
        ):
            raise PermissionError(f"the signed-in account can't open {prop}")
        await page.wait_for_timeout(1000)
    raise TimeoutError("Search Console's URL inspection box never appeared")


async def _dialog_text(page: Page) -> str:
    texts = []
    # Search Console's error box ("Oops! Something went wrong") is an alertdialog.
    for role in ("dialog", "alertdialog"):
        for dialog in await page.get_by_role(role).all():
            if await dialog.is_visible():
                text = (await dialog.inner_text()).strip()
                # The navigation drawer also has role=dialog; it's never what we wait for.
                if text and "URL inspection" not in text:
                    texts.append(" ".join(_lines(text)))
    return " | ".join(texts)


async def _google_error(page: Page) -> str | None:
    """Search Console's own error after a click, in its words, wherever it shows it."""
    body = " ".join(_lines(await page.inner_text("body")))
    lowered = body.lower()
    for words in GOOGLE_ERRORS:
        at = lowered.find(words)
        if at >= 0:
            return body[max(0, at - 40) : at + 160].strip()
    return None


async def request_indexing(page: Page, prop: str, url: str, *, recrawl: bool) -> Result:
    await _open_property(page, prop)
    box = page.locator('input[aria-label^="Inspect any URL"]').first
    await box.fill(url)
    await box.press("Enter")
    button = page.get_by_role("button", name="REQUEST INDEXING")
    deadline = time.monotonic() + INSPECT_TIMEOUT_MS / 1000
    while True:
        if await button.count() and await button.first.is_visible():
            break
        body = await page.inner_text("body")
        lowered = body.lower()
        if "not in property" in lowered or "isn't in this property" in lowered:
            return Result("failed", None, f"Search Console says the page isn't in {prop}")
        dialog = await _dialog_text(page)
        if "quota" in dialog.lower():
            return Result("quota_exceeded", None, dialog[:300])
        if time.monotonic() > deadline:
            return Result("failed", _verdict(body), "the inspection never finished")
        await page.wait_for_timeout(1500)
    verdict = _verdict(await page.inner_text("body"))
    if verdict and verdict.startswith("URL is on Google") and not recrawl:
        return Result("already_indexed", verdict)
    await button.first.click()
    deadline = time.monotonic() + LIVE_TEST_SECONDS
    while time.monotonic() < deadline:
        await page.wait_for_timeout(1500)
        dialog = await _dialog_text(page)
        lowered = dialog.lower()
        if not any(words in lowered for words in GOOGLE_ERRORS):
            error = await _google_error(page)
            if error:
                await _dismiss(page)
                return Result("failed", verdict, f"Search Console said: {error[:250]}")
        # "Testing if live URL can be indexed" and then "Submitting request" (with a Cancel
        # button) are both still in progress; only the box after them is the answer.
        if not dialog or "testing if live url" in lowered or "submitting request" in lowered:
            continue
        if "indexing requested" in lowered:
            result = Result("requested", verdict)
        elif "quota" in lowered:
            result = Result("quota_exceeded", verdict, dialog[:300])
        elif "rejected" in lowered or "issues were detected" in lowered:
            result = Result("not_indexable", verdict, dialog[:300])
        elif any(words in lowered for words in GOOGLE_ERRORS):
            result = Result("failed", verdict, f"Search Console said: {dialog[:250]}")
        else:
            result = Result("failed", verdict, dialog[:300])
        await _dismiss(page)
        return result
    return Result("failed", verdict, "the live test didn't finish within four minutes")


async def _dismiss(page: Page) -> None:
    for name in ("Dismiss", "Got it", "Close", "OK"):
        control = page.get_by_role("button", name=name)
        if await control.count() and await control.first.is_visible():
            await control.first.click()
            return


async def signed_in_account(browser: BrowserContext) -> str | None:
    """The Google account Search Console shows, or None when it wants a sign-in."""
    page = await browser.new_page()
    try:
        await page.goto(f"{GSC}?hl=en", wait_until="domcontentloaded")
        account = page.locator('a[aria-label^="Google Account"]').first
        for _ in range(30):
            if "accounts.google.com" in page.url or "/search-console/about" in page.url:
                return None
            if await account.count():
                label = await account.get_attribute("aria-label") or ""
                found = re.search(r"\(([^)]+@[^)]+)\)", label)
                return found.group(1) if found else "signed in"
            await page.wait_for_timeout(1000)
        return None
    finally:
        await page.close()


async def _shot(page: Page, name: str) -> None:
    folder = os.environ.get("SHOTS_DIR")
    if not folder:
        return
    path = Path(folder)
    try:
        await page.screenshot(path=path / f"{int(time.time())}-{name}.png")
    except Exception:  # noqa: BLE001 - a missing screenshot never matters
        return
    await asyncio.to_thread(_keep_newest, path, 30)


def _keep_newest(path: Path, count: int) -> None:
    for old in sorted(path.glob("*.png"))[:-count]:
        old.unlink(missing_ok=True)


class Tin:
    def __init__(self, base: str, token: str):
        self.client = httpx.AsyncClient(
            base_url=base.rstrip("/"),
            headers={"Authorization": f"Bearer {token}"},
            timeout=30,
        )

    async def claim(self, *, signed_in: bool, account: str | None) -> dict | None:
        response = await self.client.post(
            "/api/search-indexing/worker/claim", json={"signed_in": signed_in, "account": account}
        )
        response.raise_for_status()
        return response.json()["job"]

    async def finish(self, job_id: str, result: Result) -> None:
        response = await self.client.post(
            f"/api/search-indexing/worker/requests/{job_id}",
            json={"outcome": result.outcome, "verdict": result.verdict, "detail": result.detail},
        )
        if response.status_code != 409:  # 409: Tin already took the row back
            response.raise_for_status()

    async def release(self, job_id: str) -> None:
        response = await self.client.post(f"/api/search-indexing/worker/requests/{job_id}/release")
        if response.status_code != 409:
            response.raise_for_status()


async def run(browser: BrowserContext, tin: Tin) -> None:
    account: str | None = None
    checked = 0.0
    while True:
        try:
            if account is None or time.monotonic() - checked > IDLE_CHECK_SECONDS:
                account = await signed_in_account(browser)
                checked = time.monotonic()
                if account is None:
                    log.warning("Search Console wants a sign-in; waiting for a person")
            job = await tin.claim(signed_in=account is not None, account=account)
        except Exception:  # noqa: BLE001 - Tin or the browser hiccuped; ask again later
            log.exception("claim failed")
            await asyncio.sleep(POLL_SECONDS)
            continue
        if job is None:
            await asyncio.sleep(POLL_SECONDS)
            continue
        log.info("requesting %s (%s)", job["url"], job["property"])
        page = await browser.new_page()
        try:
            result = await request_indexing(
                page, job["property"], job["url"], recrawl=job["recrawl"]
            )
        except SignedOut:
            account = None
            await tin.release(job["id"])
            await page.close()
            continue
        except PermissionError as exc:
            result = Result("no_access", None, str(exc))
        except Exception as exc:  # noqa: BLE001 - the page changed or broke; say so on the row
            log.exception("request failed")
            await _shot(page, "error")
            result = Result("failed", None, f"the worker hit {type(exc).__name__}")
        if result.outcome == "failed":
            await _shot(page, "failed")
        await page.close()
        log.info("%s: %s %s", job["url"], result.outcome, result.detail or "")
        try:
            await tin.finish(job["id"], result)
        except Exception:  # noqa: BLE001 - the lease runs out and Tin hands the row out again
            log.exception("report failed")
        await asyncio.sleep(PAUSE_SECONDS)


def _profile() -> Path:
    default = Path.home() / ".config/gsc-indexer/chrome-profile"
    return Path(os.environ.get("CHROME_PROFILE", default))


async def _window_titles() -> str:
    """The titles on the worker's display, or nothing when they can't be read."""
    try:
        process = await asyncio.create_subprocess_exec(
            "xwininfo",
            "-root",
            "-tree",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except FileNotFoundError:
        return ""
    out, _ = await process.communicate()
    return out.decode(errors="replace")


async def signin() -> int:
    """A plain Chrome (no automation, no debugging port) on the worker's profile: Google lets
    a person sign in there. The worker must be stopped first; Chrome locks its profile.

    The worker stays stopped while this window is open, so it closes itself once Search Console
    opens signed in. If that is never seen, it waits for the person to close it."""
    process = await asyncio.create_subprocess_exec(
        os.environ.get("CHROME", "google-chrome"),
        f"--user-data-dir={_profile()}",
        "--no-first-run",
        "--no-default-browser-check",
        f"{GSC}?hl=en",
    )
    seen = 0
    while True:
        try:
            return await asyncio.wait_for(process.wait(), WINDOW_POLL_SECONDS)
        except TimeoutError:
            pass
        seen = seen + 1 if SIGNED_IN_WINDOW in await _window_titles() else 0
        # Twice in a row: the page has settled, not just passed by during the sign-in.
        if seen == 2:
            log.info("Search Console opened signed in; closing the window")
            # SIGTERM lets Chrome save its cookies before it exits.
            process.terminate()


async def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    command = argv[0] if argv else "run"
    if command == "signin":
        return await signin()
    if command not in {"run", "check", "try"} or (command == "try" and len(argv) != 3):
        print(__doc__)
        return 2
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch_persistent_context(
            str(_profile()),
            channel="chrome",
            headless=False,
            no_viewport=True,
            # Chrome as a person runs it: no automation banner or webdriver flag for Google
            # to read off the page.
            ignore_default_args=["--enable-automation"],
            args=["--disable-blink-features=AutomationControlled", "--no-first-run"],
        )
        try:
            if command == "check":
                print(await signed_in_account(browser) or "signed out")
                return 0
            if command == "try":
                page = await browser.new_page()
                try:
                    result = await request_indexing(page, argv[1], argv[2], recrawl=False)
                finally:
                    await page.close()
                print(json.dumps(result.__dict__, indent=2))
                return 0
            token_file = Path(os.environ["TIN_WORKER_TOKEN_FILE"])
            token = (await asyncio.to_thread(token_file.read_text)).strip()
            await run(browser, Tin(os.environ.get("TIN_URL", "https://app.tin.computer"), token))
        finally:
            await browser.close()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
