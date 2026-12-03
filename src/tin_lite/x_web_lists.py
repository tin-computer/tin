"""Writing X Lists through Tin's own X web session: creating a client's private List and adding
its members. Used only by intel.sources_seed's seeding (intel_x_seed), never by the read path.

The reader (x_web.py) reads every client's List for daily intelligence through the same
@tincomputer session. Bursts of automated writes are what gets a cookie session locked, and a
locked session stops every client's daily X, so the writes here are kept small and apart:

- a writer of its own (`writer`), with its own pacing, never the process's shared reader;
- one attempt per write: CreateList is not idempotent, so an answer that never arrives is
  `unknown`, never sent again; ListAddMember is sent once and its refusal recorded;
- the caller paces member adds far apart and stops at the first sign of trouble (a rate limit,
  a session problem, a changed client), rather than retrying.

Query IDs rotate. The IDs below are the ones X's web client used when this was written; an
operator's TIN_LITE_X_WEB_QUERY_IDS go first, and a write whose ID X no longer serves raises
`changed` so the operator sets a fresh one rather than this guessing.
"""

from __future__ import annotations

import json
from typing import Any

import httpx

from tin_lite import x_web

# X's web client on 2026-12-02 (its SearchTimeline ID matched x_web's that day); `changed`
# says when X has moved on.
WRITE_QUERY_IDS: dict[str, tuple[str, ...]] = {
    "CreateList": ("zdGzorOEOslDL4XEbe2INw",),
    "ListAddMember": ("-Kf1YVC1rNKkPvPFk7YXZw",),
}
# The features X's client sends with both writes.
WRITE_FEATURES = {
    "profile_label_improvements_pcf_label_in_post_enabled": True,
    "responsive_web_profile_redirect_enabled": True,
    "rweb_tipjar_consumption_enabled": False,
    "verified_phone_label_enabled": False,
    "responsive_web_graphql_timeline_navigation_enabled": True,
}
NAME_MAX = 25
DESCRIPTION_MAX = 100
# Writes come at least this far apart from this writer, whatever the caller does.
WRITE_GAP_SECONDS = 5.0


class XListWriter(x_web.XWeb):
    """Tin's X session, writing Lists. One per seeding activity; never shared with reads."""

    def __init__(self, auth_token: str, ct0: str, *, query_ids=None, **kwargs) -> None:
        kwargs.setdefault("gap", WRITE_GAP_SECONDS)
        super().__init__(auth_token, ct0, **kwargs)
        for name, ids in WRITE_QUERY_IDS.items():
            self._ids[name] = list(ids)
            override = (query_ids or {}).get(name)
            if isinstance(override, str) and x_web.QUERY_ID.match(override):
                self._ids[name] = [override] + [i for i in ids if i != override]

    async def _write(self, name: str, variables: dict[str, Any]) -> dict:
        """One write, one attempt per query ID X might still serve. Raises XWebError; an
        answer that never came is `unknown` (it may have been applied)."""
        for query_id in list(self._ids[name]):
            url = f"{x_web.GRAPHQL}/{query_id}/{name}"
            body = json.dumps(
                {"variables": variables, "features": WRITE_FEATURES, "queryId": query_id}
            )

            async def send(url=url, body=body):
                async with self._client() as client:
                    return await client.post(url, headers=self._headers(), content=body)

            try:
                response = await self._paced(send)
            except httpx.HTTPError as exc:
                raise x_web.XWebError(
                    "unknown", f"X didn't answer the {name} ({type(exc).__name__})"
                ) from None
            if response.status_code == 401:
                raise x_web.XWebError("session", "X ended the writer's session")
            if response.status_code == 429:
                raise x_web.XWebError("rate_limited", "X's limit for List writes is spent")
            if response.status_code == 403 and x_web._locked(response):
                raise x_web.XWebError("session", "X locked or suspended the account")
            if response.status_code >= 500:
                raise x_web.XWebError("unknown", f"X answered HTTP {response.status_code}")
            if response.status_code == 404 or x_web._validation_failed(response):
                continue
            return x_web._data(response)
        raise x_web.XWebError("changed", f"X no longer serves {name} as Tin asks; set its query ID")

    async def create_list(self, name: str, description: str = "") -> str:
        """A new private List owned by this account; its ID."""
        name = name.strip()[:NAME_MAX]
        if not name:
            raise x_web.XWebError("refused", "a List needs a name")
        data = await self._write(
            "CreateList",
            {"isPrivate": True, "name": name, "description": description[:DESCRIPTION_MAX]},
        )
        found = (data.get("list") or {}) if isinstance(data, dict) else {}
        list_id = found.get("id_str") or found.get("rest_id")
        if not isinstance(list_id, str) or not x_web.ID.match(list_id):
            raise x_web.XWebError("unknown", "X didn't say which List it created")
        return list_id

    async def add_member(self, list_id: str, user_id: str) -> None:
        """Add one account to a List this account owns."""
        if not x_web.ID.match(list_id) or not x_web.ID.match(user_id):
            raise x_web.XWebError("refused", "List and account IDs are digits only")
        await self._write("ListAddMember", {"listId": list_id, "userId": user_id})


def writer(settings) -> XListWriter | None:
    """A fresh writer for the configured session, or None when there is none."""
    if not x_web.configured(settings):
        return None
    return XListWriter(
        settings.x_web_auth_token.get_secret_value(),
        settings.x_web_ct0.get_secret_value(),
        query_ids=getattr(settings, "x_web_query_ids", None) or {},
    )
