"""Tin's X reader over x.com's web session: X's timeline shapes read into Tin's public post
shape, and every way X answers badly named. Synthetic answers in X's web shapes; no network."""

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest
from pydantic import SecretStr

from tin_lite import x_web
from tin_lite.x_web import XWeb, XWebError

READER = "2079610460933165056"
LIST = "2125213001850495223"


def user(uid, name, *, protected=False):
    return {
        "__typename": "User",
        "rest_id": uid,
        "core": {"screen_name": name, "name": name.title()},
        "legacy": {"protected": protected} if protected else {},
        "privacy": {"protected": protected},
    }


def tweet(pid, at, text="Shipping a lakehouse connector today.", *, by=None, **legacy):
    # X puts the quoted post and the long text beside `legacy`, the reposted post inside it.
    top = ("note_tweet", "views", "wrap", "quoted_status_result")
    extra = {k: legacy.pop(k) for k in top if k in legacy}
    result = {
        "__typename": "Tweet",
        "rest_id": pid,
        "core": {"user_results": {"result": by or user("11", "dataperson")}},
        "views": extra.get("views", {"count": "1200"}),
        "legacy": {
            "created_at": at,
            "full_text": text,
            "retweet_count": 2,
            "reply_count": 1,
            "favorite_count": 9,
            "quote_count": 0,
            "bookmark_count": 3,
            "entities": {"urls": []},
            **legacy,
        },
    }
    for key in ("note_tweet", "quoted_status_result"):
        if key in extra:
            result[key] = extra[key]
    if extra.get("wrap"):
        return {"__typename": "TweetWithVisibilityResults", "tweet": result}
    return result


def entry(result, eid="tweet-1"):
    return {
        "entryId": eid,
        "content": {"itemContent": {"tweet_results": {"result": result}}},
    }


def cursor(value):
    return {"entryId": "cursor-bottom", "content": {"cursorType": "Bottom", "value": value}}


def instructions(*entries):
    return [{"type": "TimelineAddEntries", "entries": list(entries)}]


def list_timeline(*entries):
    return {
        "data": {
            "list": {"tweets_timeline": {"timeline": {"instructions": instructions(*entries)}}}
        }
    }


def search_timeline(*entries):
    timeline = {"timeline": {"instructions": instructions(*entries)}}
    return {"data": {"search_by_raw_query": {"search_timeline": timeline}}}


MON = "Tue Nov 24 12:00:00 +0000 2026"
EARLIER = "Tue Nov 24 09:00:00 +0000 2026"
LAST_MONTH = "Thu Oct 01 08:00:00 +0000 2026"


# Parsing: X's timeline shapes into Tin's public post shape.


def test_a_timeline_page_reads_reposts_quotes_long_posts_threads_and_wrappers():
    long_text = "A long post. " * 40
    repost = tweet(
        "50",
        MON,
        "RT @vendor: Our pricing changed",
        by=user("12", "member"),
        retweeted_status_result={"result": tweet("49", LAST_MONTH, by=user("13", "vendor"))},
    )
    quote = tweet(
        "48",
        "Tue Nov 24 11:00:00 +0000 2026",
        "Worth reading",
        entities={"urls": [{"expanded_url": "https://vendor.example/p"}]},
        quoted_status_result={"result": tweet("40", LAST_MONTH, "Pricing update")},
    )
    note = tweet(
        "47",
        "Tue Nov 24 10:00:00 +0000 2026",
        long_text[:270],
        note_tweet={
            "note_tweet_results": {
                "result": {
                    "text": long_text,
                    "entity_set": {"urls": [{"expanded_url": "https://docs.example/long"}]},
                }
            }
        },
        wrap=True,
    )
    thread = {
        "entryId": "list-conversation-1",
        "content": {
            "items": [
                {"item": {"itemContent": {"tweet_results": {"result": tweet("46", EARLIER)}}}},
                # The same post again further down the module: read once.
                {"item": {"itemContent": {"tweet_results": {"result": tweet("46", EARLIER)}}}},
            ]
        },
    }
    hidden = tweet("45", EARLIER, by=user("14", "private", protected=True))
    page = x_web.page_posts(
        instructions(
            entry(repost, "t1"),
            entry(quote, "t2"),
            entry(note, "t3"),
            thread,
            entry(hidden, "t5"),
            cursor("DAABCgAB"),
        )
    )
    posts = {p["id"]: p for p in page["posts"]}
    assert list(posts) == ["49", "48", "47", "46"]
    # A repost is the reposted post, with who reposted it.
    assert posts["49"]["reposted_by"]["username"] == "member"
    assert posts["49"]["author"]["username"] == "vendor"
    assert posts["49"]["created_at"] == "2026-10-01T08:00:00Z"
    assert posts["49"]["reposted_at"] == "2026-11-24T12:00:00Z"
    assert posts["48"]["reposted_at"] is None
    assert posts["48"]["quoted"]["text"] == "Pricing update"
    assert posts["48"]["urls"][0]["expanded_url"] == "https://vendor.example/p"
    assert posts["47"]["text"] == long_text
    assert posts["47"]["urls"][0]["expanded_url"] == "https://docs.example/long"
    assert posts["46"]["public_metrics"] == {
        "repost_count": 2,
        "reply_count": 1,
        "like_count": 9,
        "quote_count": 0,
        "bookmark_count": 3,
        "impression_count": 1200,
    }
    assert posts["46"]["url"] == "https://x.com/i/web/status/46"
    assert page["left_out_protected"] == 1
    assert page["next_token"] == "DAABCgAB"  # noqa: S105
    # The timeline's own oldest time: the repost entry is today's, not last month's.
    assert page["oldest_at"] == "2026-11-24T09:00:00Z"


def test_a_repost_of_a_protected_post_is_left_out_and_counted():
    repost = tweet(
        "60",
        MON,
        "RT",
        retweeted_status_result={
            "result": tweet("59", MON, by=user("15", "locked", protected=True))
        },
    )
    page = x_web.page_posts(instructions(entry(repost)))
    assert page["posts"] == [] and page["left_out_protected"] == 1


def test_unreadable_entries_are_skipped_not_fatal():
    broken = {"__typename": "TweetTombstone"}
    no_author = {"__typename": "Tweet", "rest_id": "70", "legacy": {"full_text": "x"}}
    page = x_web.page_posts(
        instructions(entry(broken), entry(no_author), entry(tweet("71", MON)), {"content": None})
    )
    assert [p["id"] for p in page["posts"]] == ["71"]
    assert x_web.page_posts(None) == {
        "posts": [],
        "left_out_protected": 0,
        "next_token": None,
        "oldest_at": None,
    }


# Requests: X's answers, good and bad, through a mock transport.


class X:
    """x.com, answering by operation name from a script of responses."""

    def __init__(self, routes):
        self.routes = routes
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        key = request.url.path.rsplit("/", 1)[-1] or request.url.host
        answers = self.routes[key]
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        return answer(request) if callable(answer) else answer

    def ids(self, name):
        return [r.url.path.split("/")[-2] for r in self.requests if r.url.path.endswith(name)]


def reader(routes, **kwargs):
    x = X(routes)
    slept: list[float] = []

    async def sleep(seconds):
        slept.append(seconds)

    web = XWeb("token", "ct0", transport=httpx.MockTransport(x), sleep=sleep, gap=0, **kwargs)
    return web, x, slept


def ok(body):
    return httpx.Response(200, json=body)


def list_info_body(owner=READER, members=12):
    return {
        "data": {
            "list": {
                "id_str": LIST,
                "name": "Market",
                "mode": "Private",
                "member_count": members,
                "user_results": {"result": {"rest_id": owner}},
            }
        }
    }


async def test_the_reader_reads_who_it_is_the_list_and_a_page():
    settings_page = httpx.Response(
        200,
        headers={"set-cookie": f"twid=u%3D{READER}; Path=/; Domain=.x.com"},
        text='<script>{"screen_name":"tincomputer"}</script>',
    )
    web, x, _ = reader(
        {
            "account": [settings_page],
            "ListByRestId": [ok(list_info_body())],
            "ListLatestTweetsTimeline": [ok(list_timeline(entry(tweet("80", MON)), cursor("c2")))],
        }
    )
    assert await web.account() == {"id": READER, "username": "tincomputer"}
    assert await web.account() == {"id": READER, "username": "tincomputer"}  # cached
    assert await web.list_info(LIST) == {
        "id": LIST,
        "owner_id": READER,
        "private": True,
        "member_count": 12,
    }
    page = await web.list_page(LIST, "c1")
    assert [p["id"] for p in page["posts"]] == ["80"] and page["next_token"] == "c2"  # noqa: S105
    settings_request, info_request, page_request = x.requests
    # The settings page is asked for as a browser would; the API as the web client.
    assert "authorization" not in settings_request.headers
    assert settings_request.headers["cookie"] == "auth_token=token; ct0=ct0"
    assert info_request.headers["x-csrf-token"] == "ct0"
    assert json.loads(page_request.url.params["variables"]) == {
        "listId": LIST,
        "count": 100,
        "cursor": "c1",
    }


async def test_a_list_x_doesnt_know_is_none_and_a_bad_id_is_refused():
    web, _, _ = reader({"ListByRestId": [ok({"data": {"list": {"id_str": LIST}}})]})
    assert await web.list_info(LIST) is None
    with pytest.raises(XWebError) as refused:
        await web.list_info("12; DROP")
    assert refused.value.kind == "refused"


async def test_search_pages_until_it_has_enough_and_posts_its_variables_in_the_url():
    first = search_timeline(
        *(entry(tweet(str(100 + n), MON), f"t{n}") for n in range(20)), cursor("s2")
    )
    second = search_timeline(
        *(entry(tweet(str(200 + n), MON), f"u{n}") for n in range(20)), cursor("s3")
    )
    web, x, _ = reader({"SearchTimeline": [ok(first), ok(second)]})
    result = await web.search("lakehouse lang:en", 30)
    assert len(result["posts"]) == 30
    assert [r.method for r in x.requests] == ["POST", "POST"]
    variables = json.loads(x.requests[1].url.params["variables"])
    assert variables["rawQuery"] == "lakehouse lang:en" and variables["cursor"] == "s2"
    assert json.loads(x.requests[0].content)["queryId"] == x.ids("SearchTimeline")[0]


async def test_a_search_with_no_new_posts_stops():
    same = search_timeline(entry(tweet("300", MON)), cursor("again"))
    web, x, _ = reader({"SearchTimeline": [ok(same)]})
    assert len((await web.search("mcp", 100))["posts"]) == 1
    assert len(x.requests) == 2


@pytest.mark.parametrize(
    ("answer", "kind"),
    [
        (httpx.Response(401, json={"errors": [{"code": 32}]}), "session"),
        (httpx.Response(403, json={"errors": [{"code": 326, "message": "locked"}]}), "session"),
        (httpx.Response(403, json={"errors": [{"code": 220, "message": "nope"}]}), "refused"),
        (httpx.Response(200, text="<html>not json</html>"), "changed"),
        (httpx.Response(200, content=b"x" * (x_web.MAX_BODY_BYTES + 1)), "changed"),
        # Plausible but unusable: an answer with no data in it.
        (ok({"errors": [{"message": "Something went wrong"}]}), "refused"),
        (httpx.Response(429, headers={"x-rate-limit-reset": "9999999999"}), "rate_limited"),
    ],
)
async def test_each_bad_answer_is_named(answer, kind):
    web, _, _ = reader({"ListLatestTweetsTimeline": [answer]})
    with pytest.raises(XWebError) as failed:
        await web.list_page(LIST)
    assert failed.value.kind == kind


async def test_a_list_page_without_a_timeline_is_refused():
    web, _, _ = reader({"ListLatestTweetsTimeline": [ok({"data": {"list": {}}})]})
    with pytest.raises(XWebError) as refused:
        await web.list_page(LIST)
    assert refused.value.kind == "refused"


async def test_a_rate_window_ending_soon_is_waited_out(monkeypatch):
    monkeypatch.setattr(x_web.time, "time", lambda: 1_000_000.0)
    spent = httpx.Response(429, headers={"x-rate-limit-reset": "1000020"})
    page = ok(list_timeline(entry(tweet("90", MON))))
    web, _, slept = reader({"ListLatestTweetsTimeline": [spent, page]})
    assert [p["id"] for p in (await web.list_page(LIST))["posts"]] == ["90"]
    assert slept == [21.0]


async def test_brief_failures_are_retried_then_named():
    page = ok(list_timeline(entry(tweet("91", MON))))
    web, x, _ = reader({"ListLatestTweetsTimeline": [httpx.Response(502), page]})
    assert [p["id"] for p in (await web.list_page(LIST))["posts"]] == ["91"]

    def drop(request):
        raise httpx.ConnectError("reset", request=request)

    web, x, _ = reader({"ListLatestTweetsTimeline": [drop]})
    with pytest.raises(XWebError) as failed:
        await web.list_page(LIST)
    assert failed.value.kind == "unavailable" and len(x.requests) == x_web.RETRIES


async def test_a_retired_query_id_falls_through_to_the_next_and_reloads_once():
    page = ok(search_timeline(entry(tweet("92", MON))))
    gone = httpx.Response(404)
    ids = x_web.QUERY_IDS["SearchTimeline"]
    web, x, _ = reader({"SearchTimeline": [gone] + [page]})
    assert [p["id"] for p in (await web.search("mcp", 10))["posts"]] == ["92"]
    assert x.ids("SearchTimeline") == list(ids[:2])

    # Every ID retired, and x.com's scripts name none: X changed, said once, after one reload.
    web, x, _ = reader(
        {
            "SearchTimeline": [gone],
            "home": [httpx.Response(200, text="<html>no scripts</html>")],
        }
    )
    with pytest.raises(XWebError) as failed:
        await web.search("mcp", 10)
    assert failed.value.kind == "changed"
    assert x.ids("SearchTimeline") == list(ids)
    assert sum(r.url.path == "/home" for r in x.requests) == 1


async def test_todays_query_id_is_found_in_x_coms_scripts():
    bundle = "https://abs.twimg.com/responsive-web/client-web/main.abc123.js"
    script = 'e.exports={queryId:"NewSearchId_123",operationName:"SearchTimeline"}'
    page = ok(search_timeline(entry(tweet("93", MON))))
    validation = ok({"errors": [{"extensions": {"code": "GRAPHQL_VALIDATION_FAILED"}}]})
    calls = {"n": 0}

    def search(request):
        calls["n"] += 1
        return page if "NewSearchId_123" in request.url.path else validation

    web, x, _ = reader(
        {
            "SearchTimeline": [search],
            "home": [httpx.Response(200, text=f'<script src="{bundle}"></script>')],
            "main.abc123.js": [httpx.Response(200, text=script)],
        }
    )
    assert [p["id"] for p in (await web.search("mcp", 10))["posts"]] == ["93"]
    assert x.ids("SearchTimeline")[-1] == "NewSearchId_123"


async def test_an_operator_override_is_tried_first_and_the_baked_ids_kept():
    page = ok(list_timeline(entry(tweet("94", MON))))
    web, x, _ = reader(
        {"ListLatestTweetsTimeline": [httpx.Response(404), page]},
        query_ids={"ListLatestTweetsTimeline": "Override_ABC", "Unknown": "x"},
    )
    await web.list_page(LIST)
    assert x.ids("ListLatestTweetsTimeline") == [
        "Override_ABC",
        x_web.QUERY_IDS["ListLatestTweetsTimeline"][0],
    ]


async def test_the_account_is_read_from_the_session_or_named():
    expired = httpx.Response(302, headers={"location": "https://x.com/i/flow/login"})
    web, _, _ = reader({"account": [expired]})
    with pytest.raises(XWebError) as failed:
        await web.account()
    assert failed.value.kind == "session"
    web, _, _ = reader({"account": [httpx.Response(200, text="<html></html>")]})
    with pytest.raises(XWebError) as failed:
        await web.account()
    assert failed.value.kind == "changed"


async def test_an_account_x_holds_for_a_check_is_a_session_to_verify():
    # 2026-12-13: X answered the settings page with a 307 until the account passed X's check
    # in its app; the cookies worked again after, unchanged.
    held = httpx.Response(307, headers={"location": "https://x.com/account/access"})
    web, _, _ = reader({"account": [held]})
    with pytest.raises(XWebError) as failed:
        await web.account()
    assert failed.value.kind == "session" and failed.value.verify
    expired = httpx.Response(302, headers={"location": "https://x.com/i/flow/login"})
    web, _, _ = reader({"account": [expired]})
    with pytest.raises(XWebError) as failed:
        await web.account()
    assert failed.value.kind == "session" and not failed.value.verify


async def test_a_fresh_account_read_asks_x_again():
    page = httpx.Response(
        200, headers={"set-cookie": f"twid=u%3D{READER}; Path=/; Domain=.x.com"}, text=""
    )
    held = httpx.Response(307, headers={"location": "https://x.com/account/access"})
    web, _, _ = reader({"account": [page, held]})
    assert await web.account() == {"id": READER, "username": ""}
    assert await web.account() == {"id": READER, "username": ""}  # cached: X not asked
    with pytest.raises(XWebError) as failed:
        await web.account(fresh=True)
    assert failed.value.verify


def test_the_reader_is_one_per_process_and_only_when_configured():
    assert x_web.reader(SimpleNamespace(x_web_auth_token=None, x_web_ct0=None)) is None
    settings = SimpleNamespace(
        x_web_auth_token=SecretStr("a"), x_web_ct0=SecretStr("b"), x_web_query_ids=None
    )
    assert x_web.reader(settings) is x_web.reader(settings)
    rotated = SimpleNamespace(
        x_web_auth_token=SecretStr("c"), x_web_ct0=SecretStr("d"), x_web_query_ids=None
    )
    assert x_web.reader(rotated) is not x_web.reader(settings)
