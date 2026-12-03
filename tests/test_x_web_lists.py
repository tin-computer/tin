"""Writing a client's X List through Tin's web session: one attempt per write, the List's ID
read back, and every way X answers named so the seeding can stop rather than push through."""

from __future__ import annotations

import json

import httpx
import pytest

from tin_lite import x_web_lists
from tin_lite.x_web import XWebError

LIST = "2125213001850495223"


async def no_sleep(_seconds):
    return None


def writer(handler, **kwargs):
    return x_web_lists.XListWriter(
        "auth", "ct0", transport=httpx.MockTransport(handler), sleep=no_sleep, **kwargs
    )


async def test_create_list_sends_a_private_list_and_reads_its_id():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"data": {"list": {"id_str": LIST, "name": "Acme"}}})

    assert await writer(handler).create_list("Acme market", "Tin") == LIST
    [request] = seen
    assert request.method == "POST"
    assert request.url.path.endswith("/CreateList")
    body = json.loads(request.content)
    assert body["variables"] == {"isPrivate": True, "name": "Acme market", "description": "Tin"}
    assert request.headers["x-csrf-token"] == "ct0"


async def test_add_member_sends_the_list_and_the_account():
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"data": {"list": {"id_str": LIST}}})

    await writer(handler).add_member(LIST, "44196397")
    assert seen[0]["variables"] == {"listId": LIST, "userId": "44196397"}


async def test_a_lost_answer_is_unknown_and_never_resent():
    calls = []

    def handler(request):
        calls.append(request)
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(XWebError) as raised:
        await writer(handler).create_list("Acme market")
    assert raised.value.kind == "unknown"
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("status", "body", "kind"),
    [
        (401, {}, "session"),
        (429, {}, "rate_limited"),
        (403, {"errors": [{"code": 326, "message": "locked"}]}, "session"),
        (503, {}, "unknown"),
        (200, {"errors": [{"message": "user not found"}]}, "refused"),
    ],
)
async def test_every_bad_answer_has_a_kind(status, body, kind):
    with pytest.raises(XWebError) as raised:
        await writer(lambda request: httpx.Response(status, json=body)).add_member(LIST, "1")
    assert raised.value.kind == kind


async def test_a_query_id_x_no_longer_serves_is_changed_and_an_override_goes_first():
    paths = []

    def handler(request):
        paths.append(request.url.path)
        return httpx.Response(404)

    with pytest.raises(XWebError) as raised:
        await writer(handler, query_ids={"ListAddMember": "freshQueryId123"}).add_member(LIST, "1")
    assert raised.value.kind == "changed"
    assert "freshQueryId123" in paths[0]


async def test_ids_and_names_are_checked_before_x_is_asked():
    def handler(request):
        raise AssertionError("X must not be called")

    with pytest.raises(XWebError):
        await writer(handler).add_member("not-a-list", "1")
    with pytest.raises(XWebError):
        await writer(handler).create_list("   ")
