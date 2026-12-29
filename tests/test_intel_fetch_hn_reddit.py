"""The client's HN and Reddit fetchers keep the prototype's items on the same answers.

`hn-reddit-expected.json` was written once by the prototype's hn_reddit.py; `hn-reddit.json`
routes the same threads as Algolia's and ScrapeCreators' answers.
"""

from __future__ import annotations

import json

from intel_client_fakes import FIXTURES, WINDOW, hn_reddit_reader

from tin_lite import intel_daily
from tin_lite.intel_fetch import config, hn_reddit, run_sources
from tin_lite.intel_fetch.http import Response

FIELDS = (
    "source_type",
    "source",
    "source_url",
    "url",
    "discussion_url",
    "title",
    "author",
    "published_at",
    "text",
    "engagement",
)


async def _nap(_seconds):
    return None


def _settings(found):
    return {
        **found,
        "fetched_at": "2026-11-24T13:00:00Z",
        "hn_trees": {},
        "reddit_trees": {},
        "reddit_key": "key",
        "sleep": _nap,
    }


async def test_items_match_the_prototype():
    reader, cfg = hn_reddit_reader()
    sources, found = hn_reddit.expand(cfg)
    ready, skipped = config.select({"sources": sources}, "client")
    assert not skipped
    items, statuses = await run_sources(
        hn_reddit.METHODS, ready, WINDOW, reader, settings=_settings(found)
    )
    expected = {
        row["url"]: row for row in json.loads((FIXTURES / "hn-reddit-expected.json").read_text())
    }
    got = {item["url"]: {name: item.get(name) for name in FIELDS} for item in items}
    assert set(got) == set(expected)
    for url, row in expected.items():
        assert got[url] == {name: row[name] for name in FIELDS}, url
    by_id = {s["id"]: s for s in statuses}
    assert by_id["hn:caboodle"]["status"] == "empty"
    assert by_id["reddit:healthit"]["status"] == "ok"
    # "Fabricated" doesn't match the whole word "Fabric".
    assert by_id["reddit:dataengineering"]["items_in_window"] == 1


def test_expand_makes_one_source_per_query_and_subreddit_with_tin_endpoints():
    _reader, cfg = hn_reddit_reader()
    cfg = json.loads(json.dumps(cfg))
    cfg["hn"]["endpoint"] = "http://169.254.169.254/latest"
    cfg["hn"]["queries"].append({"q": "Epic Clarity", "tags": ["comment"]})
    sources, found = hn_reddit.expand(cfg)
    assert [s["id"] for s in sources] == [
        "hn:epic-clarity",
        "hn:caboodle",
        "hn:epic-clarity-2",
        "reddit:healthit",
        "reddit:dataengineering",
    ]
    assert found["hn"]["extra_params"] == {"typoTolerance": "false"}
    # The config names an endpoint; Tin reads its own.
    assert "169.254" not in json.dumps(found)


def test_combine_reads_both_files_and_reports_a_broken_one():
    _reader, cfg = hn_reddit_reader()
    rss_raw = (FIXTURES / "rss-sources.json").read_bytes()
    combined, problems = intel_daily.combine(
        {intel_daily.RSS_PATH: rss_raw, intel_daily.HN_REDDIT_PATH: json.dumps(cfg).encode()}
    )
    assert not problems
    methods = [s["method"] for s in combined["sources"]]
    assert methods.count("hn") == 2 and methods.count("reddit") == 2 and "crossref" in methods
    assert combined["settings"]["rss"]["exclude_outlets"] == ["MarketBeat"]
    broken, problems = intel_daily.combine(
        {intel_daily.RSS_PATH: rss_raw, intel_daily.HN_REDDIT_PATH: b"{not json"}
    )
    assert [p["name"] for p in problems] == [intel_daily.HN_REDDIT_PATH]
    assert all(s["method"] not in {"hn", "reddit"} for s in broken["sources"])


async def _read(reader, source_id, **settings):
    _reader, cfg = hn_reddit_reader()
    sources, found = hn_reddit.expand(cfg)
    sub = next(s for s in sources if s["id"] == source_id)
    items, (status,) = await run_sources(
        hn_reddit.METHODS, [sub], WINDOW, reader, settings={**_settings(found), **settings}
    )
    return items, status


async def test_an_empty_answer_is_asked_for_again():
    """ScrapeCreators sometimes answers 200 with nothing in it: a thread without its post or its
    comments, or a subreddit without posts."""
    reader, _cfg = hn_reddit_reader()
    route, empty = reader.route, {"/subreddit": 1, "/post/comments": 2}

    def empty_first(url):
        for path, body in (
            ("/subreddit", {"success": True, "posts": [], "after": None}),
            (
                "/post/comments",
                {
                    "success": True,
                    "post": {"title": None if empty["/post/comments"] == 2 else "How do you"},
                    "comments": [],
                },
            ),
        ):
            if f"{path}?" in url and empty[path]:
                empty[path] -= 1
                return json.dumps(body).encode()
        return route(url)

    reader.route = empty_first
    waits = []

    async def nap(seconds):
        waits.append(seconds)

    items, status = await _read(reader, "reddit:healthit", sleep=nap)
    assert waits == [4, 4, 8]
    assert status["status"] == "ok" and len(items) == 3
    assert "We built our own pipeline." in items[0]["text"]


async def test_a_thread_that_stays_empty_keeps_its_post():
    reader, _cfg = hn_reddit_reader()
    route = reader.route
    reader.route = lambda url: b'{"success": true}' if "/post/comments?" in url else route(url)
    items, status = await _read(reader, "reddit:healthit")
    assert status["status"] == "ok"
    assert items[0]["text"] == "Our team copies tables by hand."


async def test_pages_are_read_back_to_the_windows_start():
    reader, cfg = hn_reddit_reader()
    base = next(
        r["body"]["posts"][0]
        for r in json.loads((FIXTURES / "hn-reddit.json").read_text())["responses"]
        if r["params"].get("subreddit") == "dataengineering"
    )
    until = int(WINDOW.until.timestamp())
    # Newest first, an hour apart: one after the window, 25 inside it, then older ones.
    posts = [
        {
            **base,
            "id": f"n{i}",
            "permalink": f"/r/x/comments/n{i}/",
            "created_utc": until - 3600 * i,
        }
        for i in range(-1, 40)
    ]
    for post in posts:
        post["url"] = "https://www.reddit.com" + post["permalink"]
        post["title"] = "Fabric"

    def route(url):
        start = int(url.partition("after=")[2] or 0)
        page = posts[start : start + 10]
        return json.dumps({"success": True, "posts": page, "after": str(start + 10)}).encode()

    reader.route = route
    items, status = await _read(reader, "reddit:dataengineering")
    assert len(reader.requests) == 3
    assert [i["discussion_url"].split("/")[-2] for i in items] == [
        f"n{i}" for i in range(24, -1, -1)
    ]


async def test_a_failed_later_page_keeps_the_newest_posts():
    reader, _cfg = hn_reddit_reader()
    route = reader.route

    def second_fails(url):
        if "after=" in url:
            return Response(500, b"", url, "HTTP 500")
        body = route(url)
        return body.replace(b'"after": null', b'"after": "t3_d1"') if body else body

    reader.route = second_fails
    items, status = await _read(reader, "reddit:dataengineering")
    assert status["status"] == "ok" and len(items) == 1


async def test_a_refusal_fails_only_its_subreddit_at_once():
    reader, _cfg = hn_reddit_reader()
    reader.route = lambda url: Response(402, b"", url, "HTTP 402: out of credits")
    items, status = await _read(reader, "reddit:dataengineering")
    assert items == [] and status["status"] == "failed"
    assert status["error"] == "FetchError: ScrapeCreators: HTTP 402: out of credits"
    assert len(reader.requests) == 1


async def test_a_lasting_rate_limit_is_reported_as_one():
    reader, _cfg = hn_reddit_reader()
    reader.route = lambda url: Response(429, b"", url, "HTTP 429: slow down")
    items, status = await _read(reader, "reddit:dataengineering")
    assert items == [] and "HTTP 429" in status["error"]
    assert len(reader.requests) == hn_reddit.REDDIT_TRIES


async def test_without_a_key_reddit_says_so_and_asks_nothing():
    reader, _cfg = hn_reddit_reader()
    items, status = await _read(reader, "reddit:healthit", reddit_key=None)
    assert items == [] and reader.requests == []
    assert "TIN_LITE_SCRAPECREATORS_API_KEY" in status["error"]


def test_only_an_outside_link_replaces_the_thread_as_a_posts_address():
    perma = "https://www.reddit.com/r/x/comments/a/b/"
    for url in (
        "/r/y/comments/c/d/",
        "https://i.redd.it/a.png",
        "https://www.reddit.com/gallery/a",
    ):
        assert hn_reddit._post_url({"url": url}, perma) == perma
    assert hn_reddit._post_url({"url": "https://a.example/b"}, perma) == "https://a.example/b"


def test_a_subreddit_gets_a_longer_deadline_than_the_default():
    from tin_lite.intel_fetch import deadline

    settings = intel_daily.group_settings("reddit", {"settings": {}})
    assert deadline({"id": "reddit:x", "method": "reddit"}, settings) == 900
    assert deadline({"id": "hn:x", "method": "hn"}, settings) == 300
