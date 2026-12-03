"""The client's X List: read through Tin's own X account's web session, owned Lists only,
retweets dropped, the window respected, and each way X can fail named."""

from __future__ import annotations

import pytest
from intel_client_fakes import WINDOW

from tin_lite.intel_fetch import x_list
from tin_lite.x_web import XWebError

READER = "2079610460933165056"
LIST = "2125213001850495223"


def post(pid, at, text="A post about lakehouses.", **extra):
    return {
        "id": pid,
        "url": f"https://x.com/i/web/status/{pid}",
        "text": text,
        "created_at": at,
        "author": {"id": "1", "username": "dataperson", "name": "Data Person"},
        "public_metrics": {"like_count": 3, "repost_count": 1, "impression_count": 90},
        "urls": extra.pop("urls", []),
        "media": [],
        "quoted": extra.pop("quoted", None),
        "reposted_by": extra.pop("reposted_by", None),
    }


PAGES = {
    None: {
        "posts": [
            post("30", "2026-11-24T12:00:00.000Z"),
            post("29", "2026-11-24T11:00:00.000Z", text="RT @other: copied text…"),
            post(
                "28",
                "2026-11-24T10:00:00.000Z",
                text="Worth reading",
                quoted={"text": "Our pricing changed today.", "author": {"username": "vendor"}},
                urls=[
                    {"expanded_url": "https://t.co/x", "unwound_url": "https://vendor.example/p"}
                ],
            ),
            post("27", "2026-11-24T09:00:00.000Z", reposted_by={"username": "member"}),
        ],
        "next_token": "page2",
        "oldest_at": "2026-11-24T09:00:00Z",
    },
    "page2": {
        "posts": [
            post("26", "2026-11-23T14:00:00.000Z"),
            post("25", "2026-11-23T12:00:00.000Z"),  # before the window: the read stops here
        ],
        "next_token": "page3",
        "oldest_at": "2026-11-23T12:00:00Z",
    },
    "page3": {
        "posts": [post("24", "2026-11-22T12:00:00.000Z")],
        "next_token": None,
        "oldest_at": "2026-11-22T12:00:00Z",
    },
}


class FakeWeb:
    """x_web.XWeb as the reader account sees it: who it is, the List, and its pages."""

    def __init__(self, *, pages=None, owner=READER, members=12, info=True, fail=None):
        self.pages = PAGES if pages is None else pages
        self.owner = owner
        self.members = members
        self.info = info
        self.fail = fail or {}
        self.asked: list = []

    def _maybe_fail(self, where):
        if where in self.fail:
            raise self.fail[where]

    async def account(self):
        self._maybe_fail("account")
        return {"id": READER, "username": "tincomputer"}

    async def list_info(self, list_id):
        self._maybe_fail("list_info")
        if not self.info:
            return None
        return {
            "id": list_id,
            "owner_id": self.owner,
            "private": True,
            "member_count": self.members,
        }

    async def list_page(self, list_id, cursor=None):
        assert list_id == LIST
        self.asked.append(cursor)
        self._maybe_fail(cursor or "page1")
        return {"left_out_protected": 0, **self.pages[cursor]}


async def read(web, *, keep_retweets=False):
    kept: list = []
    beats: list = []

    async def put(items):
        kept.extend(items)

    status = await x_list.read_list(
        web,
        list_id=LIST,
        window=WINDOW,
        keep_retweets=keep_retweets,
        put=put,
        heartbeat=beats.append,
    )
    return status, kept


async def test_pages_until_the_window_with_retweets_dropped_and_quotes_kept():
    web = FakeWeb()
    status, kept = await read(web)
    assert web.asked == [None, "page2"]  # page 2 reaches back before the window: no page 3
    assert [item["url"].rsplit("/", 1)[-1] for item in kept] == ["30", "28", "26"]
    quote = next(item for item in kept if item["url"].endswith("/28"))
    assert "[quoting @vendor]: Our pricing changed today." in quote["text"]
    assert "[links] https://vendor.example/p" in quote["text"]
    assert quote["source"] == "@dataperson" and quote["source_type"] == "x"
    assert quote["source_url"] == f"https://x.com/i/lists/{LIST}"
    assert status["status"] == "ok" and status["pages"] == 2
    assert status["retweets_dropped"] == 2 and status["items_in_window"] == 3
    # The web session reads for nothing.
    assert status["est_supplier_usd"] == 0.0


async def test_retweets_kept_when_the_saved_workflow_asks():
    status, kept = await read(FakeWeb(), keep_retweets=True)
    assert len(kept) == 5 and status["retweets_dropped"] == 0
    assert any(item["text"].startswith("[reposted by @member; first posted") for item in kept)


async def test_paging_follows_the_timelines_own_times_not_a_reposts_date():
    """A repost carries its original's date; the timeline entry's time decides the stop."""
    pages = {
        None: {
            "posts": [post("40", "2026-11-24T12:00:00Z", reposted_by={"username": "m"})],
            "next_token": "more",
            # The repost's original is from last month, but it was reposted inside the window.
            "oldest_at": "2026-11-24T11:00:00Z",
        },
        "more": {
            "posts": [post("39", "2026-11-24T10:00:00Z")],
            "next_token": None,
            "oldest_at": "2026-11-24T10:00:00Z",
        },
    }
    pages[None]["posts"][0]["created_at"] = "2026-10-01T00:00:00Z"
    web = FakeWeb(pages=pages)
    status, kept = await read(web)
    assert web.asked == [None, "more"]
    assert [item["url"].rsplit("/", 1)[-1] for item in kept] == ["39"]


async def test_a_repost_of_an_older_post_counts_when_it_was_reposted():
    """12-03, Databasin's List: 24 of 62 reposts were of posts older than a day."""
    repost = post("70", "2026-10-01T08:00:00Z", reposted_by={"username": "member"})
    repost["reposted_at"] = "2026-11-24T08:00:00Z"
    stale = post("71", "2026-10-01T08:00:00Z", reposted_by={"username": "member"})
    stale["reposted_at"] = "2026-11-20T08:00:00Z"
    pages = {None: {"posts": [repost, stale], "next_token": None, "oldest_at": None}}
    status, kept = await read(FakeWeb(pages=pages), keep_retweets=True)
    (item,) = kept
    assert item["url"].endswith("/70") and item["published_at"] == "2026-11-24T08:00:00Z"
    assert item["text"].startswith("[reposted by @member; first posted 2026-10-01]")
    assert status["items_in_window"] == 1


def test_every_unread_reason_is_a_skip_with_wording():
    for reason in ("x_no_list", "x_no_reader", "x_not_enrolled", "x_list_not_enrolled"):
        status = x_list.skipped(reason)
        assert status["status"] == "skipped" and status["error"] == x_list.REASONS[reason]
    assert x_list.SKIPPED <= set(x_list.REASONS)
    assert set(x_list.KIND_REASONS.values()) <= set(x_list.REASONS)
    assert not x_list.OLD_REASONS & set(x_list.REASONS)


async def test_a_list_the_reader_doesnt_own_is_never_read():
    web = FakeWeb(owner="44196397")
    status, kept = await read(web)
    assert status["status"] == "skipped" and status["reason"] == "x_list_not_owned"
    assert web.asked == [] and kept == []


async def test_a_list_x_doesnt_know_is_skipped():
    """Deleted, or never the reader's: ListByRestId answers with the id alone."""
    web = FakeWeb(info=False)
    status, _ = await read(web)
    assert status["status"] == "skipped" and status["reason"] == "x_list_unavailable"
    assert web.asked == []


async def test_a_list_with_no_members_fails_with_its_reason():
    """Prod 2026-11-26: Paloma's and Tin's Lists came back `empty` every day and the analysts
    blamed Thanksgiving. A List with no members is a failure with a named reason."""
    web = FakeWeb(members=0)
    status, kept = await read(web)
    assert status["status"] == "failed" and status["reason"] == "x_list_no_members"
    assert status["error"] == x_list.REASONS["x_list_no_members"]
    assert web.asked == [] and kept == []


async def test_a_list_x_returns_no_posts_for_fails_rather_than_reads_as_quiet():
    """Plausible but unusable: X answers page 1 with no posts at all."""
    web = FakeWeb(pages={None: {"posts": [], "next_token": None, "oldest_at": None}})
    status, kept = await read(web)
    assert status["status"] == "failed" and status["reason"] == "x_list_no_posts"
    assert status["pages"] == 1 and kept == []
    # Posts that all fall outside the window are a quiet day, still `empty`.
    old = post("9", "2026-01-01T00:00:00Z")
    quiet = FakeWeb(pages={None: {"posts": [old], "next_token": None, "oldest_at": None}})
    status, _ = await read(quiet)
    assert status["status"] == "empty" and status["reason"] is None


async def test_only_protected_posts_are_not_an_empty_list():
    """Every post on the page was from a protected account: the List works, the day is quiet."""
    web = FakeWeb(
        pages={None: {"posts": [], "next_token": None, "oldest_at": None, "left_out_protected": 3}}
    )
    status, _ = await read(web)
    assert status["status"] == "empty" and status["reason"] is None


@pytest.mark.parametrize(
    ("kind", "reason", "outcome"),
    [
        ("session", "x_session", "skipped"),
        ("changed", "x_changed", "skipped"),
        ("refused", "x_list_unavailable", "skipped"),
        ("rate_limited", "x_rate_limited", "failed"),
        ("unavailable", "x_unavailable", "failed"),
    ],
)
async def test_a_reader_failure_before_any_page_names_its_reason(kind, reason, outcome):
    web = FakeWeb(fail={"list_info": XWebError(kind, "X said no")})
    status, _ = await read(web)
    assert status["status"] == outcome and status["reason"] == reason
    assert status["error"] == x_list.REASONS[reason]
    # Founders read the sentence: never X's words or Tin's plumbing.
    assert "X said no" not in status["error"]


async def test_a_failure_mid_read_keeps_the_pages_already_read():
    web = FakeWeb(fail={"page2": XWebError("rate_limited", "429")})
    status, kept = await read(web)
    assert status["reason"] == "x_rate_limited" and status["pages"] == 1
    assert status["status"] == "ok" and len(kept) == 2
    # Nothing in the window on the pages read: empty, still with its reason.
    web = FakeWeb(fail={"page2": XWebError("unavailable", "502")})
    web.pages = {**PAGES, None: {**PAGES[None], "posts": [post("1", "2026-01-01T00:00:00Z")]}}
    status, kept = await read(web)
    assert status["status"] == "empty" and status["reason"] == "x_unavailable" and kept == []


async def test_the_read_stops_at_the_runaway_guard(monkeypatch):
    monkeypatch.setattr(x_list, "X_MAX_PAGES", 3)
    endless = {
        cursor: {
            "posts": [post(str(n), "2026-11-24T12:00:00Z")],
            "next_token": f"p{n + 1}",
            "oldest_at": "2026-11-24T12:00:00Z",
        }
        for n, cursor in enumerate([None, "p1", "p2", "p3"])
    }
    web = FakeWeb(pages=endless)
    status, _ = await read(web)
    assert web.asked == [None, "p1", "p2"] and status["pages"] == 3
