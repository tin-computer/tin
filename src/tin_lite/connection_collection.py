"""Closed collection contract shared by the extension and trusted activities."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from typing import Literal
from urllib.parse import parse_qs, quote, unquote, urlsplit, urlunsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

KEY = "connections.collect"
PROVIDER = "network.linkedin"
CAPABILITY = "connections.read"
WORKFLOW_ID = UUID("6f2915b7-bcae-4fbc-985f-7eea4df11d16")
POLICY = {
    "version": 1,
    "friends": 3,
    "pages_per_friend": 20,
    "people_per_friend": 200,
    "seconds_per_friend": 900,
    "job_seconds": 2700,
    "lease_seconds": 90,
    "max_page_records": 50,
    "max_batch_bytes": 200_000,
}
POLICY_V2 = {**POLICY, "version": 2, "waiting_seconds": 86400}
MODES = ("local_only", "cloud_only", "cloud_preferred")
TERMINAL = frozenset({"completed", "partial", "failed", "stopped"})
LOCAL_BACKUP_REASONS = frozenset({"cloud_unavailable", "session_expired", "cloud_failed"})
STOP_REASONS = frozenset({"challenge", "rate_limited", "account_changed", "access_denied"})


# Which check stopped the cloud preparing a friend. A finite name, never page or profile text:
# it travels from the sandbox with the error and lands in the friend's coverage.
PREPARATION_DETAILS = frozenset(
    {
        "lookup_none",
        "lookup_many",
        "lookup_too_large",
        "profile_link_changed",
        "no_member_id",
        "no_name",
        "no_connections_link",
        "connections_link_other_member",
        "name_heading_missing",
        "name_heading_repeated",
        "no_degree_badge",
        "many_degree_badges",
    }
)


# Which check a results page failed, the same way: it says what LinkedIn's page looked like to
# Tin, on the page's receipt, the job's coverage and the run's operator detail.
SEARCH_DETAILS = frozenset(
    {
        "document_incomplete",
        "document_too_large",
        "document_language",
        "stylesheet",
        "visibility_unknown",
        "too_many_people",
        "empty_with_people",
        "no_page_number",
        "other_page_number",
        "no_next_control",
        "many_next_controls",
        "no_people",
    }
)


class CollectionError(ValueError):
    """Finite errors may be exposed without reflecting records or session material."""

    def __init__(self, code: str, detail: str | None = None):
        super().__init__(code)
        self.code = code
        self.detail = detail if detail in PREPARATION_DETAILS | SEARCH_DETAILS else None


def canonical_json(value) -> str:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def digest(value) -> str:
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def profile_url(value: str) -> str:
    if not isinstance(value, str) or len(value) > 700:
        raise CollectionError("invalid_profile")
    parsed = urlsplit(value.strip())
    if (
        parsed.scheme != "https"
        or parsed.hostname not in {"www.linkedin.com", "linkedin.com"}
        or parsed.username
        or parsed.password
        or parsed.port is not None
    ):
        raise CollectionError("invalid_profile")
    match = re.fullmatch(r"/in/([^/]+)/?", parsed.path)
    if not match:
        raise CollectionError("invalid_profile")
    identifier = unquote(match[1])
    if not identifier or len(identifier) > 300 or any(c in identifier for c in "/\\?#\x00"):
        raise CollectionError("invalid_profile")
    if any(ord(c) < 32 for c in identifier):
        raise CollectionError("invalid_profile")
    return "https://www.linkedin.com/in/" + quote(identifier, safe="-._~")


class ClosedModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class CollectionInputs(ClosedModel):
    project_id: str
    # No friends: one search of the member's whole second-degree network, in the cloud.
    friends: list[str] = Field(default_factory=list, max_length=3)
    keywords: str = Field(default="", max_length=300)
    # A place, as LinkedIn's location search names it; only for the whole network.
    location: str = Field(default="", max_length=100)
    execution: Literal["local_only", "cloud_only", "cloud_preferred"] = "local_only"
    # Another member whose connected LinkedIn the run reads; None is the run's starter.
    account: str | None = Field(default=None, min_length=1, max_length=200)

    @field_validator("friends")
    @classmethod
    def friends_valid(cls, values):
        normalized = [profile_url(value) for value in values]
        if len(set(normalized)) != len(normalized):
            raise CollectionError("duplicate_friend")
        return normalized

    @field_validator("keywords")
    @classmethod
    def keywords_valid(cls, value):
        if any(ord(c) < 32 for c in value):
            raise CollectionError("invalid_keywords")
        return value.strip()

    @field_validator("location")
    @classmethod
    def location_valid(cls, value):
        if any(ord(c) < 32 for c in value):
            raise CollectionError("invalid_location")
        return " ".join(value.split())


def validate_inputs(project_id: UUID, inputs: dict) -> dict:
    """Validate caller inputs with trusted project context; return caller fields only."""
    from tin_lite.workflow_inputs import WorkflowInputError

    if "project_id" in inputs:
        raise WorkflowInputError("project_id is bound by Tin and cannot be supplied as input")
    try:
        parsed = CollectionInputs.model_validate({**inputs, "project_id": str(project_id)})
    except ValidationError as exc:
        fields = {error["loc"][0] for error in exc.errors(include_input=False, include_url=False)}
        if "friends" in fields:
            message = (
                "Enter 1–3 different LinkedIn profile URLs for your first-degree connections, "
                "separated by commas. Names alone are not supported."
            )
        elif "keywords" in fields:
            message = "Enter a keyword query of up to 300 characters on one line."
        elif "location" in fields:
            message = "Enter a location of up to 100 characters on one line, such as Istanbul."
        elif "account" in fields:
            message = "Choose a project member's LinkedIn account, or leave it empty for yours."
        else:
            message = "Choose Local only, Cloud preferred or Cloud only for collection."
        raise WorkflowInputError(message) from None
    if not parsed.friends and parsed.execution == "local_only":
        raise WorkflowInputError(
            "Searching your whole network runs in the cloud. Choose Cloud only or Cloud "
            "preferred, or add up to three friends to search their connections in Chrome."
        )
    if parsed.friends and parsed.location:
        raise WorkflowInputError(
            "A location narrows a search of your whole network. Leave the friends empty to "
            "use it, or remove the location."
        )
    # An unset account stays out, so inputs saved before it existed keep their exact shape.
    return parsed.model_dump(exclude={"project_id"}, exclude_none=True)


def budget(job) -> dict[str, int]:
    """The pages, people and seconds one search may take, from the run's pinned policy. The
    whole network is one search with the budget of all its friends."""

    policy = job["policy"]
    if job["inputs"]["friends"]:
        return {
            "pages": policy["pages_per_friend"],
            "people": policy["people_per_friend"],
            "seconds": policy["seconds_per_friend"],
        }
    return {
        "pages": policy["pages_per_friend"] * policy["friends"],
        "people": policy["people_per_friend"] * policy["friends"],
        "seconds": policy["job_seconds"],
    }


# Whose connected LinkedIn a run reads: a project member's Tin account ID, as list_integrations
# lists them under network.linkedin `accounts`. Left out, it's the member who starts the run.
# Another member's account runs in the cloud with their saved session; local collection needs
# their own Chrome.
ACCOUNT_FIELD = {
    "type": "string",
    "minLength": 1,
    "maxLength": 200,
    "title": "LinkedIn account (optional)",
    "description": (
        "Leave empty to use your own LinkedIn. Or choose another project member who connected "
        "their LinkedIn with cloud reading on, to run this with their account in the cloud."
    ),
    "x-tin-ui": {"advanced": True},
}

INPUT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "project_id": {"type": "string", "format": "uuid"},
        "friends": {
            "type": "array",
            "title": "Friends' LinkedIn profile URLs (optional)",
            "description": (
                "Leave empty to search your whole second-degree network in the cloud. Or paste "
                "profile links for up to three first-degree connections, separated by commas, "
                "to search only their connections."
            ),
            "maxItems": 3,
            "uniqueItems": True,
            "items": {"type": "string", "maxLength": 700},
        },
        "keywords": {
            "type": "string",
            "maxLength": 300,
            "default": "",
            "title": "Keywords (optional)",
            "description": (
                "Narrow the LinkedIn search with a term such as founder, investor or "
                "designer. Leave blank to collect without a keyword filter. Only your "
                "second-degree connections are included."
            ),
        },
        "location": {
            # No default: collections saved before it existed keep their exact inputs.
            "type": "string",
            "maxLength": 100,
            "title": "Location (optional)",
            "description": (
                "Only when searching your whole network: a place such as Istanbul or "
                "Germany. Tin uses LinkedIn's closest match."
            ),
        },
        "execution": {
            "type": "string",
            "enum": list(MODES),
            "default": "local_only",
            "title": "Collection mode",
            "description": (
                "Local only uses your Chrome browser. Cloud preferred uses cloud collection "
                "with a local backup when possible. "
                "Keep Chrome open and awake for local collection."
            ),
        },
        "account": ACCOUNT_FIELD,
    },
    "required": ["project_id"],
}


class Actor(ClosedModel):
    key: str = Field(min_length=1, max_length=1000)
    name: str = Field(default="", max_length=200)
    profile_url: str | None = None

    @field_validator("profile_url")
    @classmethod
    def url_valid(cls, value):
        return profile_url(value) if value is not None else None

    @field_validator("key")
    @classmethod
    def key_valid(cls, value):
        if value.startswith("https://"):
            return profile_url(value)
        if re.fullmatch(r"avatar:/[A-Za-z0-9_./%-]{1,900}", value):
            return value
        raise CollectionError("invalid_actor")


class CollectionSource(ClosedModel):
    # A friend's connections, or (no friend) the member's whole second-degree network.
    friend_url: str | None
    friend_name: str = Field(max_length=200)
    actor: Actor
    first_degree: Literal[True] | None
    collection_url: str = Field(max_length=2500)
    query_id: str | None = Field(default=None, max_length=200)

    @field_validator("friend_url")
    @classmethod
    def friend_valid(cls, value):
        return profile_url(value) if value is not None else None

    @model_validator(mode="after")
    def one_kind(self):
        if (self.friend_url is None) != (self.first_degree is None):
            raise CollectionError("invalid_collection_view")
        return self

    @field_validator("query_id")
    @classmethod
    def query_valid(cls, value):
        if value is not None and not re.fullmatch(
            r"voyagerSearchDashClusters\.[a-f0-9]{20,64}", value
        ):
            raise CollectionError("unsupported_search_contract")
        return value

    def scope(self, *, keywords: str) -> str:
        url = urlsplit(self.collection_url)
        if (
            url.scheme != "https"
            or url.netloc != "www.linkedin.com"
            or url.path.rstrip("/") != "/search/results/people"
            or url.fragment
        ):
            raise CollectionError("invalid_collection_view")
        params = parse_qs(url.query, keep_blank_values=True)
        if params.get("spellCorrectionEnabled") == ["true"]:
            params.pop("spellCorrectionEnabled")
        if params.get("prioritizeMessage") == ["false"]:
            params.pop("prioritizeMessage")
        if any(len(v) != 1 for v in params.values()):
            raise CollectionError("invalid_collection_view")
        if self.friend_url is None:
            return network_scope(params, keywords)
        try:
            friends = json.loads(params.get("connectionOf", [""])[0])
            if isinstance(friends, str):
                friends = [friends]
            degree = json.loads(params.get("network", [""])[0])
        except (ValueError, TypeError):
            raise CollectionError("invalid_collection_view") from None
        if (
            not isinstance(friends, list)
            or len(friends) != 1
            or not isinstance(friends[0], str)
            or not re.fullmatch(r"[A-Za-z0-9:_-]{1,256}", friends[0])
            or degree != ["S"]
            or params.get("keywords", [""])[0] != keywords
        ):
            raise CollectionError("filters_changed")
        # No other targeting filter may be silently introduced by a browser view.
        if set(params) - {"connectionOf", "network", "keywords", "origin", "page", "sid", "trk"}:
            raise CollectionError("filters_changed")
        return friends[0]


class Person(ClosedModel):
    profile_url: str
    name: str = Field(min_length=1, max_length=200)
    headline: str = Field(default="", max_length=1000)
    location: str = Field(default="", max_length=300)
    degree: Literal["2nd"]
    visible_text: str = Field(default="", max_length=3000)
    # "X, Y & 12 other mutual connections": everyone who connects you, and the first named.
    mutual_count: int = Field(default=0, ge=0, le=100_000)
    mutual_names: list[str] = Field(default_factory=list, max_length=3)

    @field_validator("profile_url")
    @classmethod
    def url_valid(cls, value):
        return profile_url(value)

    @field_validator("mutual_names")
    @classmethod
    def names_valid(cls, values):
        if any(not name or len(name) > 200 for name in values):
            raise CollectionError("invalid_page_record")
        return values


class PageBatch(ClosedModel):
    generation: int = Field(ge=1)
    lease: str = Field(min_length=32, max_length=128)
    friend_index: int = Field(ge=0, le=2)
    # A friend's search reads up to 20 pages; the whole network, the budget of three friends.
    page: int = Field(ge=1, le=60)
    actor_key: str = Field(max_length=1000)
    source: CollectionSource
    people: list[Person] = Field(max_length=50)
    next_page: bool
    observed_at: str = Field(max_length=40)

    @model_validator(mode="after")
    def valid_page(self):
        if len(canonical_json(self.model_dump()).encode()) > POLICY["max_batch_bytes"]:
            raise CollectionError("page_too_large")
        try:
            observed = datetime.fromisoformat(self.observed_at.replace("Z", "+00:00"))
        except ValueError:
            raise CollectionError("invalid_observation") from None
        if observed.tzinfo is None or observed > datetime.now(UTC) + timedelta(minutes=2):
            raise CollectionError("invalid_observation")
        if len({p.profile_url for p in self.people}) != len(self.people):
            raise CollectionError("duplicate_page_record")
        if not self.people and self.next_page:
            raise CollectionError("unverified_empty_page")
        if self.actor_key != self.source.actor.key:
            raise CollectionError("account_changed")
        return self

    def fingerprint(self):
        return digest(sorted(p.profile_url for p in self.people))


def network_scope(params: dict, keywords: str) -> str:
    """The whole network: second degree, the run's keywords and at most one location; never a
    friend, nor any other filter."""

    try:
        degree = json.loads(params.get("network", [""])[0])
        places = json.loads(params["geoUrn"][0]) if "geoUrn" in params else []
    except (ValueError, TypeError):
        raise CollectionError("invalid_collection_view") from None
    if (
        degree != ["S"]
        or params.get("keywords", [""])[0] != keywords
        or not isinstance(places, list)
        or len(places) > 1
        or any(not isinstance(p, str) or not re.fullmatch(r"[0-9]{1,20}", p) for p in places)
    ):
        raise CollectionError("filters_changed")
    if set(params) - {"network", "keywords", "geoUrn", "origin", "page", "sid", "trk"}:
        raise CollectionError("filters_changed")
    return "network:" + "".join(places)


def failure_transition(policy: str, mode: str, reason: str) -> str:
    """Execution location changes only for a declared recoverable failure."""
    if reason in STOP_REASONS:
        return "paused"
    if mode == "cloud" and policy == "cloud_preferred" and reason in LOCAL_BACKUP_REASONS:
        return "handoff_pending"
    return "paused" if reason in {"session_expired", "browser_unavailable"} else "failed"


def view_url(value: str, page: int) -> str:
    from urllib.parse import parse_qsl, urlencode

    u = urlsplit(value)
    values = [(k, v) for k, v in parse_qsl(u.query) if k != "page"]
    values.append(("page", str(page)))
    return urlunsplit((u.scheme, u.netloc, u.path, urlencode(values), ""))


# Workflows that read LinkedIn with a project's saved session: shown where collection is on.
SESSION_EXECUTORS = frozenset(
    {
        KEY,
        "social.linkedin_engagers",
        "social.linkedin_profile_viewers",
        "social.linkedin_connections",
        "social.linkedin_feed",
        "social.linkedin_inbox",
        "social.linkedin_requests",
        "outreach.linkedin_campaign",
        "social.linkedin_messages",
    }
)


# Personal workflows that can read another member's connected LinkedIn, by their `account`
# input. The others read only their starter's, whose People and requests they also write.
# Engagers and profile viewers write relationships and events under the account they read.
# A LinkedIn campaign queues requests on the account it names (linkedin_campaign), and
# LinkedIn messages go from the account they name (linkedin_messages_store).
ACCOUNT_EXECUTORS = frozenset(
    {
        KEY,
        "social.linkedin_connections",
        "social.linkedin_engagers",
        "social.linkedin_feed",
        "social.linkedin_inbox",
        "social.linkedin_profile_viewers",
        "outreach.linkedin_campaign",
        "social.linkedin_messages",
    }
)


def account_of(run) -> str:
    """The member whose LinkedIn a personal run reads: the `account` input when the starter
    picked another member's connected LinkedIn, else the member who started it."""

    chosen = (getattr(run, "input", None) or {}).get("account")
    if getattr(run, "executor", None) in ACCOUNT_EXECUTORS and isinstance(chosen, str) and chosen:
        return chosen
    return run.started_by_clerk_user_id


def personal(workflow) -> bool:
    """Whether a workflow acts through one member's own LinkedIn session. Its runs, saved
    copies and schedules belong to that member; its ICP file and People stay the project's."""

    return workflow.executor in SESSION_EXECUTORS


# Personal workflows each member saves once: they read the member's whole account, so a second
# copy would only read it again. A collection takes profiles to read, so it can be saved more;
# so can the feed, which shows other posts a few hours later (a second copy at another time of
# day reads it twice a day).
ONE_PER_MEMBER = frozenset(
    {
        "social.linkedin_engagers",
        "social.linkedin_profile_viewers",
        "social.linkedin_connections",
    }
)
NOT_YOURS = (
    "This uses the LinkedIn of the member who saved it, so only they can change or run it. "
    "Save your own copy to use yours."
)
ALREADY_SAVED = "You already saved this workflow on this project. Change that one instead."


def viewed_by(key: str | None, owner: str | None, viewer: str) -> dict[str, bool]:
    """How a member sees a run or saved workflow: whether it's personal and, if so, whether it's
    theirs. My system shows a member only their own personal ones; Activity keeps everyone's
    and says whose LinkedIn a teammate's used."""

    personal = key in SESSION_EXECUTORS
    return {"personal": personal, "mine": personal and owner == viewer}


def owns(configured, clerk_user_id: str) -> bool:
    """Whether a member may change, pause, run or remove a saved workflow: anyone on the
    project may, except for a personal one, which only the member who saved it may."""

    return (
        getattr(configured, "workflow_key", None) not in SESSION_EXECUTORS
        or configured.created_by_clerk_user_id == clerk_user_id
    )


def cloud_ready(settings):
    # The image and worker lane are separate; the E2B account need not be.
    return bool(
        cloud_credential(settings)
        and getattr(settings, "integration_credential_key", None)
        and getattr(settings, "linkedin_cloud_template", None)
        and getattr(settings, "linkedin_cloud_enabled", False)
    )


def cloud_credential(settings):
    return getattr(settings, "linkedin_e2b_api_key", None) or getattr(settings, "e2b_api_key", None)


class LeaseCommand(ClosedModel):
    generation: int = Field(ge=1)
    lease: str = Field(min_length=32, max_length=128)
