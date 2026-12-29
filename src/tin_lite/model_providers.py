from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

import httpx
import jsonschema
from anthropic import AnthropicError, AsyncAnthropic
from anthropic import APIConnectionError as AnthropicConnectionError
from anthropic import APIStatusError as AnthropicStatusError
from anthropic import APITimeoutError as AnthropicTimeoutError
from google import genai
from google.genai import errors as google_errors
from google.genai import types as google_types
from openai import APIConnectionError as OpenAIConnectionError
from openai import APIError as OpenAIError
from openai import APIStatusError as OpenAIStatusError
from openai import APITimeoutError as OpenAITimeoutError
from openai import AsyncOpenAI

from tin_lite.settings import Settings


class ProviderName(StrEnum):
    OPENAI = "openai"
    ANTHROPIC = "anthropic"
    GEMINI = "gemini"
    OPENROUTER = "openrouter"


class ModelCapability(StrEnum):
    TEXT = "text"
    JSON_SCHEMA = "json_schema"
    REASONING_EFFORT = "reasoning_effort"
    # The provider runs web searches inside the one call and answers from what it read.
    WEB_SEARCH = "web_search"


class MessageRole(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"


class ReasoningEffort(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class ModelProviderError(RuntimeError):
    """A provider call failed without exposing provider or credential details."""

    def __init__(self, message: str, *, observation: ModelObservation | None = None) -> None:
        super().__init__(message)
        self.observation = observation


class ModelOutputTruncated(ModelProviderError):
    """The response stopped at its output-token cap, so its structured output is incomplete.

    Raised when the provider says so (an OpenAI response `incomplete` for
    `max_output_tokens`), when a response with no text used its whole output allowance
    (reasoning counts against it), or when structured output does not parse and the response
    used its whole output allowance (or did not report its usage).
    """


class ModelCapabilityError(ValueError):
    """A route cannot satisfy the workflow's declared model contract."""


@dataclass(frozen=True)
class ModelMessage:
    role: MessageRole
    content: str


@dataclass(frozen=True)
class ModelRequest:
    messages: tuple[ModelMessage, ...]
    system: str | None = None
    # A runaway guard, not an expected length: billing charges the tokens a call actually
    # used, and reasoning models spend part of this allowance before writing any answer.
    max_output_tokens: int = 32_000
    temperature: float | None = None
    reasoning_effort: ReasoningEffort | None = None
    output_schema: dict[str, Any] | None = None
    output_schema_name: str = "workflow_output"

    def required_capabilities(self) -> frozenset[ModelCapability]:
        required = {ModelCapability.TEXT}
        if self.output_schema is not None:
            required.add(ModelCapability.JSON_SCHEMA)
        if self.reasoning_effort is not None:
            required.add(ModelCapability.REASONING_EFFORT)
        return frozenset(required)


@dataclass(frozen=True)
class WebSearchRequest(ModelRequest):
    """A request whose model may search the web inside the one call. Its own type, so every
    other request (and its fingerprint) stays exactly what it was."""

    # The most searches the model may run: a runaway guard, like max_output_tokens. The model
    # decides whether and what to search.
    web_search_calls: int = 10

    def required_capabilities(self) -> frozenset[ModelCapability]:
        return super().required_capabilities() | {ModelCapability.WEB_SEARCH}


@dataclass(frozen=True)
class LocatedSearchRequest(WebSearchRequest):
    """A web-searching request asked as someone in one country would ask it (an ISO 3166 code
    such as US or GB). OpenAI and Anthropic search from there; Gemini and OpenRouter take no
    location and search as they always do. Its own type, so other requests keep their shape."""

    country: str | None = None


@dataclass(frozen=True)
class ModelUsage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    cached_input_tokens: int | None = None
    reasoning_tokens: int | None = None
    cache_write_input_tokens: int | None = None
    # Searches the provider ran inside the call; None when it didn't say.
    web_search_calls: int | None = None


@dataclass(frozen=True)
class ModelObservation:
    """Provider-reported metadata, available even when output validation fails."""

    provider: ProviderName
    model: str
    request_id: str | None
    usage: ModelUsage
    service_tier: str | None = None
    # Why the response stopped, in the provider's own words: OpenAI's status (or its
    # incomplete reason, such as `max_output_tokens`), Anthropic's stop_reason, Gemini's
    # finish_reason or OpenRouter's finish_reason. None when the provider did not say.
    stop_reason: str | None = None
    # Whether the provider said the response stopped at its output-token cap.
    output_truncated: bool | None = None


@dataclass(frozen=True)
class ModelResult:
    provider: ProviderName
    model: str
    text: str
    parsed: Any | None
    request_id: str | None
    usage: ModelUsage
    service_tier: str | None = None
    stop_reason: str | None = None
    output_truncated: bool | None = None
    # What a web-searching call searched and grounded its answer in: {"queries": [...],
    # "sources": [{"title": ..., "uri": ...}]}; None when it didn't search or can't say.
    grounding: dict[str, Any] | None = None


@dataclass(frozen=True)
class ModelRoute:
    key: str
    provider: ProviderName
    model: str
    capabilities: frozenset[ModelCapability]


class ModelProvider(Protocol):
    name: ProviderName
    capabilities: frozenset[ModelCapability]

    async def generate(
        self, *, model: str, request: ModelRequest, timeout_seconds: float | None = None
    ) -> ModelResult: ...

    async def close(self) -> None: ...


class ModelCallRecorder(Protocol):
    async def generate(
        self,
        route: ModelRoute,
        request: ModelRequest,
        call: Callable[[], Awaitable[ModelResult]],
    ) -> ModelResult: ...


class ModelRouter:
    """Selects explicit routes; provider or model names are never inferred from strings."""

    def __init__(
        self,
        *,
        providers: dict[ProviderName, ModelProvider],
        routes: tuple[ModelRoute, ...] = (),
        recorder: ModelCallRecorder | None = None,
    ) -> None:
        self._providers = dict(providers)
        self._recorder = recorder
        self._routes: dict[str, ModelRoute] = {}
        for route in routes:
            if not route.key or route.key in self._routes:
                raise ValueError("model route keys must be non-empty and unique")
            provider = self._providers.get(route.provider)
            if provider is None:
                raise ValueError(f"model route {route.key!r} has no configured provider")
            if not route.capabilities.issubset(provider.capabilities):
                raise ValueError(f"model route {route.key!r} overstates provider capabilities")
            self._routes[route.key] = route

    @property
    def configured_providers(self) -> frozenset[ProviderName]:
        return frozenset(self._providers)

    async def generate(
        self, route_key: str, request: ModelRequest, *, timeout_seconds: float | None = None
    ) -> ModelResult:
        """`timeout_seconds` overrides the provider's default wait for this call only. It is
        not part of the request, so it never changes a request fingerprint."""
        route = self._routes.get(route_key)
        if route is None:
            raise LookupError(f"model route {route_key!r} is not registered")
        missing = request.required_capabilities() - route.capabilities
        if missing:
            labels = ", ".join(sorted(item.value for item in missing))
            raise ModelCapabilityError(
                f"model route {route.key!r} cannot satisfy required capabilities: {labels}"
            )
        _validate_request(request)

        async def call() -> ModelResult:
            provider = self._providers[route.provider]
            if timeout_seconds is None:
                return await provider.generate(model=route.model, request=request)
            return await provider.generate(
                model=route.model, request=request, timeout_seconds=timeout_seconds
            )

        if self._recorder is not None:
            return await self._recorder.generate(route, request, call)
        return await call()

    async def close(self) -> None:
        for provider in self._providers.values():
            await provider.close()


# How long a provider client waits for one response unless the caller passes its own wait.
# A 32,000-token answer from a reasoning model can take several minutes; this only bounds a
# call that never returns, so it is set well above what any completed call has needed.
DEFAULT_TIMEOUT_SECONDS = 600.0

_COMMON_CAPABILITIES = frozenset(
    {
        ModelCapability.TEXT,
        ModelCapability.JSON_SCHEMA,
        ModelCapability.REASONING_EFFORT,
    }
)


def openai_one_shot_caching(model: str) -> dict[str, Any]:
    """Parameters for a request whose prompt no later request extends.

    By default GPT-5.6 and later write every prompt of 1,024 tokens or more to the prompt
    cache, billed at 1.25 times the input rate. Only a request that repeats or extends that
    whole prompt reads it back. Explicit mode with no breakpoint writes nothing, so the prompt
    costs the plain input rate. The model reads the same prompt either way. Earlier models
    don't charge for writes or take this setting.
    """
    version = re.match(r"gpt-(\d+)(?:\.(\d+))?(?![\d.])", model)
    if version is None or (int(version[1]), int(version[2] or 0)) < (5, 6):
        return {}
    return {"prompt_cache_options": {"mode": "explicit"}}


class OpenAIModelProvider:
    name = ProviderName.OPENAI
    capabilities = _COMMON_CAPABILITIES | {ModelCapability.WEB_SEARCH}

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://api.openai.com/v1",
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        client: Any | None = None,
    ) -> None:
        self._client = client or AsyncOpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout_seconds,
            max_retries=0,
        )

    async def generate(
        self, *, model: str, request: ModelRequest, timeout_seconds: float | None = None
    ) -> ModelResult:
        _validate_request(request)
        parameters: dict[str, Any] = {
            "model": model,
            "service_tier": "default",
            "input": [
                {"role": message.role.value, "content": message.content}
                for message in request.messages
            ],
            "max_output_tokens": request.max_output_tokens,
            "store": False,
        }
        if request.system is not None:
            parameters["instructions"] = request.system
        if request.temperature is not None:
            parameters["temperature"] = request.temperature
        if request.reasoning_effort is not None:
            parameters["reasoning"] = {"effort": request.reasoning_effort.value}
        if request.output_schema is not None:
            parameters["text"] = {
                "format": {
                    "type": "json_schema",
                    "name": request.output_schema_name,
                    "schema": request.output_schema,
                    "strict": True,
                }
            }
        if isinstance(request, WebSearchRequest):
            # Hosted search: the model searches and opens pages inside this one response.
            tool: dict[str, Any] = {"type": "web_search"}
            if isinstance(request, LocatedSearchRequest) and request.country:
                tool["user_location"] = {"type": "approximate", "country": request.country}
            parameters["tools"] = [tool]
            parameters["max_tool_calls"] = request.web_search_calls
            parameters["include"] = ["web_search_call.action.sources"]
        elif len(request.messages) == 1:
            # A search reads its own prompt again after each result, and a conversation
            # extends the last one: both keep the default caching.
            parameters.update(openai_one_shot_caching(model))
        try:
            client = (
                self._client
                if timeout_seconds is None
                else self._client.with_options(timeout=timeout_seconds)
            )
            response = await client.responses.create(**parameters)
        except OpenAIError as exc:
            raise ModelProviderError("OpenAI model request failed") from exc
        text = str(response.output_text or "").strip()
        usage = getattr(response, "usage", None)
        output_details = getattr(usage, "output_tokens_details", None)
        input_details = getattr(usage, "input_tokens_details", None)
        status = getattr(response, "status", None)
        incomplete = getattr(getattr(response, "incomplete_details", None), "reason", None)
        return _result(
            provider=self.name,
            model=str(getattr(response, "model", model)),
            text=text,
            request_id=_optional_string(getattr(response, "id", None)),
            service_tier=_optional_string(getattr(response, "service_tier", None)),
            request=request,
            truncated=status == "incomplete" and incomplete == "max_output_tokens",
            stop_reason=_stop_label(incomplete if status == "incomplete" else status),
            usage=ModelUsage(
                input_tokens=_optional_int(getattr(usage, "input_tokens", None)),
                output_tokens=_optional_int(getattr(usage, "output_tokens", None)),
                total_tokens=_optional_int(getattr(usage, "total_tokens", None)),
                cached_input_tokens=_optional_int(getattr(input_details, "cached_tokens", None)),
                cache_write_input_tokens=_optional_int(
                    getattr(input_details, "cache_write_tokens", None)
                ),
                reasoning_tokens=_optional_int(getattr(output_details, "reasoning_tokens", None)),
                web_search_calls=(
                    _search_calls(response) if isinstance(request, WebSearchRequest) else None
                ),
            ),
            grounding=(
                _openai_grounding(response) if isinstance(request, WebSearchRequest) else None
            ),
        )

    async def close(self) -> None:
        await self._client.close()


def _field(item: Any, name: str) -> Any:
    """A field of an SDK object or of the plain dict it may also come as."""
    return item.get(name) if isinstance(item, dict) else getattr(item, name, None)


def _source(url: Any, title: Any = "") -> dict[str, str] | None:
    if not isinstance(url, str) or not url.startswith(("https://", "http://")) or len(url) > 2000:
        return None
    return {"title": str(title or "")[:200], "uri": url}


def _grounding(queries: list, cited: list, read: list) -> dict[str, Any]:
    """Queries, cited pages ("sources") and pages read but not cited ("read"), each deduplicated
    and bounded like Gemini's grounding."""
    seen: set[str] = set()
    sources = []
    for item in cited:
        if item and item["uri"] not in seen:
            seen.add(item["uri"])
            sources.append(item)
    pages = []
    for item in read:
        if item and item["uri"] not in seen:
            seen.add(item["uri"])
            pages.append(item)
    asked = list(
        dict.fromkeys(q.strip()[:300] for q in queries if isinstance(q, str) and q.strip())
    )
    return {
        "queries": asked[:GROUNDING_ITEMS],
        "sources": sources[:GROUNDING_ITEMS],
        "read": pages[:GROUNDING_ITEMS],
    }


def _openai_grounding(response: Any) -> dict[str, Any] | None:
    """What a Responses answer searched for, the pages it cited (url_citation annotations) and
    the pages its searches returned or it opened without citing them."""
    output = _field(response, "output")
    if not isinstance(output, list):
        return None
    queries, cited, read = [], [], []
    for item in output:
        kind = _field(item, "type")
        if kind == "message":
            for part in _field(item, "content") or []:
                for note in _field(part, "annotations") or []:
                    if _field(note, "type") == "url_citation":
                        cited.append(_source(_field(note, "url"), _field(note, "title")))
        elif kind == "web_search_call":
            action = _field(item, "action")
            if action is None:
                continue
            queries.extend(_field(action, "queries") or [])
            if _field(action, "query"):
                queries.append(_field(action, "query"))
            for found in _field(action, "sources") or []:
                read.append(_source(_field(found, "url"), _field(found, "title")))
            if _field(action, "url"):  # open_page and find_in_page
                read.append(_source(_field(action, "url")))
    return _grounding(queries, cited, read)


def _search_calls(response: Any) -> int | None:
    """The searches a Responses answer ran: its web_search_call items that searched."""

    output = getattr(response, "output", None)
    if not isinstance(output, list):
        return None
    count = 0
    for item in output:
        kind = item.get("type") if isinstance(item, dict) else getattr(item, "type", None)
        if kind != "web_search_call":
            continue
        action = item.get("action") if isinstance(item, dict) else getattr(item, "action", None)
        action_type = (
            action.get("type") if isinstance(action, dict) else getattr(action, "type", None)
        )
        # Opening a page or finding text in one isn't a search; an unlabeled call counts.
        if action_type in (None, "search"):
            count += 1
    return count


# Anthropic's basic server web search, the one Claude Code searches with: the model reads the
# results itself, so its text cites them. The dynamic-filtering versions search from code
# execution and return text without citations.
ANTHROPIC_WEB_SEARCH = "web_search_20250305"
# A long server-side search loop pauses (stop_reason pause_turn) and is resumed this many times
# at most: a runaway guard, well above the two or three a buyer question has needed.
ANTHROPIC_RESUMES = 8


class AnthropicModelProvider:
    name = ProviderName.ANTHROPIC
    capabilities = _COMMON_CAPABILITIES | {ModelCapability.WEB_SEARCH}

    def __init__(
        self,
        *,
        api_key: str,
        workspace_id: str | None = None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        client: Any | None = None,
    ) -> None:
        client_options: dict[str, Any] = {
            "api_key": api_key,
            "timeout": timeout_seconds,
            "max_retries": 0,
        }
        if workspace_id is not None:
            client_options["default_headers"] = {"anthropic-workspace-id": workspace_id}
        self._client = client or AsyncAnthropic(**client_options)

    async def generate(
        self, *, model: str, request: ModelRequest, timeout_seconds: float | None = None
    ) -> ModelResult:
        _validate_request(request)
        parameters: dict[str, Any] = {
            "model": model,
            "max_tokens": request.max_output_tokens,
            "messages": [
                {"role": message.role.value, "content": message.content}
                for message in request.messages
            ],
        }
        if request.system is not None:
            parameters["system"] = request.system
        if request.temperature is not None:
            parameters["temperature"] = request.temperature
        output_config: dict[str, Any] = {}
        if request.reasoning_effort is not None:
            output_config["effort"] = request.reasoning_effort.value
        if request.output_schema is not None:
            output_config["format"] = {
                "type": "json_schema",
                "schema": request.output_schema,
            }
        if output_config:
            parameters["output_config"] = output_config
        searching = isinstance(request, WebSearchRequest)
        if searching:
            tool: dict[str, Any] = {
                "type": ANTHROPIC_WEB_SEARCH,
                "name": "web_search",
                "max_uses": request.web_search_calls,
            }
            if isinstance(request, LocatedSearchRequest) and request.country:
                tool["user_location"] = {"type": "approximate", "country": request.country}
            parameters["tools"] = [tool]
        client = (
            self._client
            if timeout_seconds is None
            else self._client.with_options(timeout=timeout_seconds)
        )
        responses: list[Any] = []
        content: list[Any] = []
        try:
            for _ in range(ANTHROPIC_RESUMES + 1 if searching else 1):
                response = await client.messages.create(**parameters)
                responses.append(response)
                content.extend(response.content)
                if getattr(response, "stop_reason", None) != "pause_turn":
                    break
                # Resume the paused search loop: the question, then everything the model has
                # produced so far, unchanged, and the container its searches ran in.
                parameters["messages"] = [
                    *parameters["messages"][: len(request.messages)],
                    {"role": "assistant", "content": list(content)},
                ]
                container = getattr(getattr(response, "container", None), "id", None)
                if isinstance(container, str) and container:
                    parameters["container"] = container
        except AnthropicError as exc:
            raise ModelProviderError("Anthropic model request failed") from exc
        response = responses[-1]
        if searching:
            text = _anthropic_text(content)
        else:
            text = "".join(
                str(block.text)
                for block in response.content
                if getattr(block, "type", None) == "text"
            ).strip()
        usages = [getattr(item, "usage", None) for item in responses]
        cache_write_tokens = _sum_optional_ints(
            *(getattr(usage, "cache_creation_input_tokens", None) for usage in usages)
        )
        cache_read_tokens = _sum_optional_ints(
            *(getattr(usage, "cache_read_input_tokens", None) for usage in usages)
        )
        # Anthropic reports uncached input separately; the shared input total includes cache.
        input_tokens = _sum_optional_ints(
            _sum_optional_ints(*(getattr(usage, "input_tokens", None) for usage in usages)),
            cache_write_tokens,
            cache_read_tokens,
        )
        output_tokens = _sum_optional_ints(
            *(getattr(usage, "output_tokens", None) for usage in usages)
        )
        searches = (
            _sum_optional_ints(
                *(
                    getattr(getattr(usage, "server_tool_use", None), "web_search_requests", 0) or 0
                    for usage in usages
                )
            )
            if searching
            else None
        )
        return _result(
            provider=self.name,
            model=str(getattr(response, "model", model)),
            text=text,
            request_id=_optional_string(getattr(response, "_request_id", None)),
            request=request,
            stop_reason=_stop_label(getattr(response, "stop_reason", None)),
            capped=getattr(response, "stop_reason", None) == "max_tokens",
            usage=ModelUsage(
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                total_tokens=_sum_optional_ints(input_tokens, output_tokens),
                cached_input_tokens=cache_read_tokens,
                cache_write_input_tokens=cache_write_tokens,
                web_search_calls=searches,
            ),
            grounding=_anthropic_grounding(content) if searching else None,
        )

    async def close(self) -> None:
        await self._client.close()


def _anthropic_text(content: list) -> str:
    """A searched answer's text. Citations split one passage into several text blocks, which run
    on; text after a search or other tool step starts a new paragraph."""
    text, after_tool = "", False
    for block in content:
        kind = getattr(block, "type", None)
        if kind == "text":
            text += ("\n\n" if after_tool and text else "") + str(block.text)
            after_tool = False
        elif kind not in ("thinking", "redacted_thinking"):
            after_tool = True
    return text.strip()


def _anthropic_grounding(content: list) -> dict[str, Any]:
    """What an answer searched for (its web_search calls), the pages its text cites, and the
    results it got back without citing them."""
    queries, cited, read = [], [], []
    for block in content:
        kind = _field(block, "type")
        if kind == "server_tool_use" and _field(block, "name") == "web_search":
            queries.append((_field(block, "input") or {}).get("query"))
        elif kind == "text":
            for citation in _field(block, "citations") or []:
                cited.append(_source(_field(citation, "url"), _field(citation, "title")))
        elif kind == "web_search_tool_result":
            results = _field(block, "content")
            # An error comes as one object, results as a list.
            for found in results if isinstance(results, list) else []:
                read.append(_source(_field(found, "url"), _field(found, "title")))
    return _grounding(queries, cited, read)


class GeminiModelProvider:
    name = ProviderName.GEMINI
    capabilities = _COMMON_CAPABILITIES | {ModelCapability.WEB_SEARCH}

    def __init__(self, *, api_key: str, client: Any | None = None) -> None:
        self._client = client or genai.Client(
            api_key=api_key,
            http_options=google_types.HttpOptions(
                api_version="v1", retry_options=google_types.HttpRetryOptions(attempts=1)
            ),
        )

    async def generate(
        self, *, model: str, request: ModelRequest, timeout_seconds: float | None = None
    ) -> ModelResult:
        _validate_request(request)
        # Standard tier, asked for explicitly: the response does not report its tier, and the
        # rate card prices this tier only (flex and priority are other prices).
        config: dict[str, Any] = {
            "max_output_tokens": request.max_output_tokens,
            "service_tier": google_types.ServiceTier.STANDARD,
        }
        if timeout_seconds is not None:
            config["http_options"] = google_types.HttpOptions(timeout=int(timeout_seconds * 1000))
        if request.system is not None:
            config["system_instruction"] = request.system
        if request.temperature is not None:
            config["temperature"] = request.temperature
        if request.reasoning_effort is not None:
            config["thinking_config"] = {"thinking_level": request.reasoning_effort.value.upper()}
        if request.output_schema is not None:
            config.update(
                {
                    "response_mime_type": "application/json",
                    "response_json_schema": request.output_schema,
                }
            )
        if isinstance(request, WebSearchRequest):
            # Grounding with Google Search: the model searches inside this one response. Gemini
            # takes no cap on searches, so web_search_calls is a guard it can't be held to.
            config["tools"] = [google_types.Tool(google_search=google_types.GoogleSearch())]
        contents = [
            google_types.Content(
                role="model" if message.role is MessageRole.ASSISTANT else "user",
                parts=[google_types.Part.from_text(text=message.content)],
            )
            for message in request.messages
        ]
        try:
            response = await self._client.aio.models.generate_content(
                model=model,
                contents=contents,
                config=google_types.GenerateContentConfig(**config),
            )
        except google_errors.APIError as exc:
            raise ModelProviderError("Gemini model request failed") from exc
        text = str(response.text or "").strip()
        usage = getattr(response, "usage_metadata", None)
        candidates = getattr(response, "candidates", None) or []
        finish = getattr(candidates[0], "finish_reason", None) if candidates else None
        finish = getattr(finish, "name", finish)
        searches = grounding = None
        if isinstance(request, WebSearchRequest):
            searches, grounding = _gemini_searches(candidates), _gemini_grounding(candidates)
            # A structured answer can cite search results while the response carries no
            # grounding metadata (11-27: the company judge, with sources and no queries). It
            # searched at least once: count one, and keep the pages it cited.
            cited = sorted(set(GROUNDING_LINK.findall(text)))
            if cited and not (grounding or {}).get("sources"):
                searches = max(searches or 0, 1)
                grounding = {
                    "queries": (grounding or {}).get("queries") or [],
                    "sources": [{"title": "", "uri": uri} for uri in cited[:GROUNDING_ITEMS]],
                }
        return _result(
            provider=self.name,
            model=str(getattr(response, "model_version", None) or model),
            text=text,
            request_id=_optional_string(getattr(response, "response_id", None)),
            service_tier="standard",
            request=request,
            stop_reason=_stop_label(finish),
            capped=finish == "MAX_TOKENS",
            usage=_gemini_usage(usage, searches=searches),
            grounding=grounding,
        )

    async def close(self) -> None:
        await self._client.aio.aclose()


class OpenRouterModelProvider:
    """OpenRouter is an explicit service, not a fallback for the direct OpenAI adapter."""

    name = ProviderName.OPENROUTER
    # Web search is OpenRouter's web plugin (Exa for models without a native search).
    capabilities = _COMMON_CAPABILITIES | {ModelCapability.WEB_SEARCH}

    def __init__(
        self,
        *,
        api_key: str,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        client: Any | None = None,
    ) -> None:
        self._client = client or AsyncOpenAI(
            api_key=api_key,
            base_url="https://openrouter.ai/api/v1",
            timeout=timeout_seconds,
            max_retries=0,
        )

    async def generate(
        self, *, model: str, request: ModelRequest, timeout_seconds: float | None = None
    ) -> ModelResult:
        _validate_request(request)
        messages = [{"role": m.role.value, "content": m.content} for m in request.messages]
        if request.system is not None:
            messages.insert(0, {"role": "system", "content": request.system})
        extra: dict[str, Any] = {"provider": {"require_parameters": True, "allow_fallbacks": False}}
        parameters: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "max_tokens": request.max_output_tokens,
            "stream": False,
            "extra_body": extra,
        }
        if request.temperature is not None:
            parameters["temperature"] = request.temperature
        if request.reasoning_effort is not None:
            extra["reasoning"] = {"effort": request.reasoning_effort.value}
        searching = isinstance(request, WebSearchRequest)
        if searching:
            # One search before the model answers; OpenRouter bills it with the call.
            extra["plugins"] = [{"id": "web"}]
        if request.output_schema is not None:
            parameters["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": request.output_schema_name,
                    "schema": request.output_schema,
                    "strict": True,
                },
            }
        try:
            client = (
                self._client
                if timeout_seconds is None
                else self._client.with_options(timeout=timeout_seconds)
            )
            response = await client.chat.completions.create(**parameters)
        except OpenAIError as exc:
            raise ModelProviderError("OpenRouter model request failed") from exc
        choices = getattr(response, "choices", None) or []
        content = getattr(choices[0].message, "content", None) if choices else None
        finish = getattr(choices[0], "finish_reason", None) if choices else None
        usage = getattr(response, "usage", None)
        input_details = getattr(usage, "prompt_tokens_details", None)
        output_details = getattr(usage, "completion_tokens_details", None)
        return _result(
            provider=self.name,
            model=str(getattr(response, "model", None) or model),
            text=content.strip() if isinstance(content, str) else "",
            request_id=_optional_string(getattr(response, "id", None)),
            request=request,
            stop_reason=_stop_label(finish),
            capped=finish == "length",
            usage=ModelUsage(
                input_tokens=_optional_int(getattr(usage, "prompt_tokens", None)),
                output_tokens=_optional_int(getattr(usage, "completion_tokens", None)),
                total_tokens=_optional_int(getattr(usage, "total_tokens", None)),
                cached_input_tokens=_optional_int(getattr(input_details, "cached_tokens", None)),
                cache_write_input_tokens=_optional_int(
                    getattr(input_details, "cache_write_tokens", None)
                ),
                reasoning_tokens=_optional_int(getattr(output_details, "reasoning_tokens", None)),
                web_search_calls=1 if searching else None,
            ),
            grounding=(
                _grounding(
                    [],
                    [
                        _source(_field(note, "url"), _field(note, "title"))
                        for annotation in (
                            getattr(choices[0].message, "annotations", None) or []
                            if choices
                            else []
                        )
                        if _field(annotation, "type") == "url_citation"
                        for note in [_field(annotation, "url_citation") or {}]
                    ],
                    [],
                )
                if searching
                else None
            ),
        )

    async def close(self) -> None:
        await self._client.close()


def configured_model_router(
    settings: Settings,
    *,
    routes: tuple[ModelRoute, ...] = (),
    recorder: ModelCallRecorder | None = None,
) -> ModelRouter:
    """Build trusted-switchboard adapters without inventing model routes."""
    providers: dict[ProviderName, ModelProvider] = {}
    if settings.luna_api_key is not None:
        providers[ProviderName.OPENAI] = OpenAIModelProvider(
            api_key=settings.luna_api_key.get_secret_value(),
            base_url=settings.luna_base_url,
            timeout_seconds=settings.luna_timeout_seconds,
        )
    if settings.anthropic_api_key is not None:
        providers[ProviderName.ANTHROPIC] = AnthropicModelProvider(
            api_key=settings.anthropic_api_key.get_secret_value(),
            workspace_id=settings.anthropic_workspace_id,
            timeout_seconds=settings.luna_timeout_seconds,
        )
    if settings.gemini_api_key is not None:
        providers[ProviderName.GEMINI] = GeminiModelProvider(
            api_key=settings.gemini_api_key.get_secret_value()
        )
    if settings.openrouter_api_key is not None:
        providers[ProviderName.OPENROUTER] = OpenRouterModelProvider(
            api_key=settings.openrouter_api_key.get_secret_value(),
            timeout_seconds=settings.luna_timeout_seconds,
        )
    return ModelRouter(providers=providers, routes=routes, recorder=recorder)


def model_failure_reason(exc: BaseException) -> str:
    """A fixed label for why a model call produced no usable result.

    Only exception classes and an integer status code are read, never a message, header or
    body, so the label is safe to keep as evidence. Provider errors wrap the SDK error that
    caused them, so the cause chain is read too.
    """
    seen: BaseException | None = exc
    for _ in range(4):
        if seen is None:
            break
        if isinstance(
            seen, TimeoutError | OpenAITimeoutError | AnthropicTimeoutError | httpx.TimeoutException
        ):
            return "provider_timeout"
        status = (
            seen.status_code
            if isinstance(seen, OpenAIStatusError | AnthropicStatusError)
            else seen.code
            if isinstance(seen, google_errors.APIError)
            else None
        )
        if isinstance(status, int) and not isinstance(status, bool) and 100 <= status <= 599:
            return f"provider_status_{status}"
        if isinstance(
            seen, OpenAIConnectionError | AnthropicConnectionError | httpx.TransportError
        ):
            return "provider_connection"
        if isinstance(seen, LookupError | ModelCapabilityError):
            return "route_unavailable"
        if isinstance(seen, ModelOutputTruncated):
            return "output_truncated"
        if isinstance(seen, ModelProviderError) and seen.observation is not None:
            return "invalid_result"
        if isinstance(seen, ValueError):
            return "invalid_result"
        seen = seen.__cause__
    return "provider_result_unavailable"


def _validate_request(request: ModelRequest) -> None:
    if not request.messages or any(not message.content.strip() for message in request.messages):
        raise ValueError("model request requires non-empty messages")
    if request.max_output_tokens < 1:
        raise ValueError("model request max_output_tokens must be positive")
    if request.temperature is not None and not 0 <= request.temperature <= 2:
        raise ValueError("model request temperature must be between 0 and 2")
    if request.output_schema is not None:
        jsonschema.Draft202012Validator.check_schema(request.output_schema)
    if isinstance(request, WebSearchRequest) and (
        type(request.web_search_calls) is not int or request.web_search_calls < 1
    ):
        raise ValueError("model request web_search_calls must be a positive integer")


def _result(
    *,
    provider: ProviderName,
    model: str,
    text: str,
    request_id: str | None,
    request: ModelRequest,
    usage: ModelUsage,
    service_tier: str | None = None,
    truncated: bool = False,
    capped: bool = False,
    stop_reason: str | None = None,
    grounding: dict[str, Any] | None = None,
) -> ModelResult:
    """`truncated`: the provider said the response stopped at its cap, and that always fails.
    `capped`: the provider said so too, but its partial text may still be usable (it is
    recorded, and an empty or unparseable answer then counts as cut off)."""
    # Unknown, not False, when the provider gave no stop signal at all.
    stopped_at_cap = True if truncated or capped else False if stop_reason is not None else None
    observation = ModelObservation(
        provider=provider,
        model=model,
        request_id=request_id,
        usage=usage,
        service_tier=service_tier,
        stop_reason=stop_reason,
        output_truncated=stopped_at_cap,
    )
    at_cap = (
        truncated
        or capped
        or (usage.output_tokens is not None and usage.output_tokens >= request.max_output_tokens)
    )
    # Reasoning counts against the cap, so a response can spend all of it before any text.
    if truncated or (not text and at_cap):
        raise ModelOutputTruncated(
            f"{provider.value} model stopped at its output-token cap", observation=observation
        )
    if not text:
        raise ModelProviderError(
            f"{provider.value} model returned no text", observation=observation
        )
    parsed: Any | None = None
    if request.output_schema is not None:
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            # Strict structured output only fails to parse when it was cut off.
            if at_cap or usage.output_tokens is None:
                raise ModelOutputTruncated(
                    f"{provider.value} model output stopped before its JSON was complete",
                    observation=observation,
                ) from exc
            raise ModelProviderError(
                f"{provider.value} model returned invalid structured output",
                observation=observation,
            ) from exc
        try:
            jsonschema.validate(parsed, request.output_schema)
        except jsonschema.ValidationError as exc:
            raise ModelProviderError(
                f"{provider.value} model returned invalid structured output",
                observation=observation,
            ) from exc
    return ModelResult(
        provider=provider,
        model=model,
        text=text,
        parsed=parsed,
        request_id=request_id,
        usage=usage,
        service_tier=service_tier,
        stop_reason=stop_reason,
        output_truncated=stopped_at_cap,
        grounding=grounding,
    )


def _stop_label(value: object) -> str | None:
    """A provider's stop or finish reason, kept only when it is a short plain label."""
    if isinstance(value, str) and 0 < len(value) <= 64 and value.isprintable():
        return value
    return None


def _optional_int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _optional_string(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _gemini_searches(candidates: list) -> int | None:
    """The searches a grounded Gemini answer ran: its grounding metadata's queries. An answer
    grounded in search results that lists no query still searched at least once (it has been
    seen: sources and no queries), so it counts one rather than none."""

    if not candidates:
        return None
    metadata = getattr(candidates[0], "grounding_metadata", None)
    if metadata is None:
        return 0
    queries = len(getattr(metadata, "web_search_queries", None) or [])
    if queries == 0 and (getattr(metadata, "grounding_chunks", None) or []):
        return 1
    return queries


# The most of a grounded answer's queries and sources Tin keeps.
GROUNDING_ITEMS = 40
# Gemini's grounding redirect link: a page a grounded answer rests on (grounding_links).
GROUNDING_LINK = re.compile(
    r"https://vertexaisearch\.cloud\.google\.com/grounding-api-redirect/[A-Za-z0-9_\-=]{8,2000}"
)


def _gemini_grounding(candidates: list) -> dict[str, Any] | None:
    """What a grounded Gemini answer searched for and the pages it rested on. The pages are
    Google's redirect links (grounding_links turns them into the pages' own addresses)."""

    metadata = getattr(candidates[0], "grounding_metadata", None) if candidates else None
    if metadata is None:
        return None
    queries = [
        query[:300]
        for query in getattr(metadata, "web_search_queries", None) or []
        if isinstance(query, str) and query
    ]
    sources = []
    for chunk in getattr(metadata, "grounding_chunks", None) or []:
        web = getattr(chunk, "web", None)
        uri = getattr(web, "uri", None)
        if isinstance(uri, str) and uri.startswith("https://"):
            title = getattr(web, "title", None)
            sources.append({"title": str(title or "")[:200], "uri": uri[:2000]})
    return {"queries": queries[:GROUNDING_ITEMS], "sources": sources[:GROUNDING_ITEMS]}


def _gemini_usage(usage: object, *, searches: int | None = None) -> ModelUsage:
    """Gemini's usage in the shape the other adapters report.

    Gemini bills thinking as output but counts it apart from candidates_token_count, so
    output is candidates plus thoughts, as OpenAI's output_tokens already includes reasoning.
    Its JSON leaves out zero counts, so a missing cached, thoughts or candidates count is zero
    once the prompt count is present. Caching is implicit: there are no cache writes to price.
    Without a prompt count the counts stay as reported, which leaves the call unpriced.
    """
    prompt = _optional_int(getattr(usage, "prompt_token_count", None))
    total = _optional_int(getattr(usage, "total_token_count", None))
    if prompt is None:
        return ModelUsage(total_tokens=total, web_search_calls=searches)
    # What searches put in front of the model is input too.
    prompt += _optional_int(getattr(usage, "tool_use_prompt_token_count", None)) or 0
    candidates, thoughts, cached = (
        _optional_int(getattr(usage, name, None)) or 0
        for name in ("candidates_token_count", "thoughts_token_count", "cached_content_token_count")
    )
    return ModelUsage(
        input_tokens=prompt,
        output_tokens=candidates + thoughts,
        total_tokens=total,
        cached_input_tokens=cached,
        reasoning_tokens=thoughts,
        cache_write_input_tokens=0,
        web_search_calls=searches,
    )


def _sum_optional_ints(*values: object) -> int | None:
    parsed = [_optional_int(value) for value in values]
    return sum(parsed) if all(value is not None for value in parsed) else None
