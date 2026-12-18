"""Immutable public-list-price contract for the isolated API credit pilot.

Not a supplier invoice. Never apply this tariff to ChatGPT OAuth observations.
"""

from tin_lite.billing_contracts import NANOS_PER_DOLLAR, digest, token_charge
from tin_lite.codex_api import (
    CONTRACT,
    DIAGRAM_CONTRACT,
    DIAGRAM_VALIDATORS,
    MODE,
    MODEL,
    PARALLEL_PROCEDURE_CONTRACT,
    PROCEDURE_CONTRACT,
    PROCEDURE_CONTRACT_V5,
    SESSION_CONTRACT,
    SESSION_CONTRACT_V4,
    parallel_requests,
    procedure_contract,
)
from tin_lite.workflow_costs import SESSION_FUNDING

RATE_CARD = {
    "id": "openai-codex-standard-2026-10-21-v1",
    "provider": "openai",
    "model": MODEL,
    "service_tier": "default",
    "source": "https://developers.openai.com/api/docs/models/gpt-6.1-sol",
    "tool_source": "https://developers.openai.com/api/docs/pricing",
    "cache_source": "https://developers.openai.com/api/docs/guides/prompt-caching",
    "unit": "USD_nanodollars_per_token",
    "standard": {"input": 2_000, "cached_input": 100, "cache_write": 2_500, "output": 10_000},
    "long_context_above_input_tokens": 272_000,
    "long_context": {
        "input": 4_000,
        "cached_input": 200,
        "cache_write": 5_000,
        "output": 15_000,
    },
    "web_search_call_nanos": 10_000_000,
}
# Cards earlier runs pinned. They still price those runs' outstanding receipts;
# new runs never select them.
HISTORICAL_RATE_CARDS = (
    {
        "id": "openai-codex-standard-2026-09-23-v1",
        "provider": "openai",
        "model": "gpt-6-sol",
        "service_tier": "default",
        "source": "https://developers.openai.com/api/docs/models/gpt-6-sol",
        "tool_source": "https://developers.openai.com/api/docs/pricing",
        "cache_source": "https://developers.openai.com/api/docs/guides/prompt-caching",
        "unit": "USD_nanodollars_per_token",
        "standard": {"input": 2_000, "cached_input": 200, "cache_write": 2_500, "output": 10_000},
        "long_context_above_input_tokens": 272_000,
        "long_context": {
            "input": 4_000,
            "cached_input": 400,
            "cache_write": 5_000,
            "output": 15_000,
        },
        "web_search_call_nanos": 10_000_000,
    },
    {
        "id": "openai-codex-standard-2026-09-12-v1",
        "provider": "openai",
        "model": "gpt-6-astra",
        "service_tier": "default",
        "source": "https://developers.openai.com/api/docs/models/gpt-6-astra",
        "tool_source": "https://developers.openai.com/api/docs/pricing",
        "cache_source": "https://developers.openai.com/api/docs/guides/prompt-caching",
        "unit": "USD_nanodollars_per_token",
        "standard": {
            "input": 10_000,
            "cached_input": 1_000,
            "cache_write": 12_500,
            "output": 50_000,
        },
        "long_context_above_input_tokens": 272_000,
        "long_context": {
            "input": 20_000,
            "cached_input": 2_000,
            "cache_write": 25_000,
            "output": 75_000,
        },
        "web_search_call_nanos": 10_000_000,
    },
)
# Reserve the entire pilot input envelope, not a guess at its cache-hit rate.
# This is a customer liability ceiling, not a promise that the supplier cannot
# exceed it (e.g. hidden search context). Tin absorbs that excess and stops calls.
REQUEST_INPUT_ENVELOPE = CONTRACT["max_observed_tokens"]
REQUEST_MAXIMUM = (
    REQUEST_INPUT_ENVELOPE * RATE_CARD["standard"]["cache_write"]
    + CONTRACT["max_output_tokens"] * RATE_CARD["standard"]["output"]
    + RATE_CARD["web_search_call_nanos"]
)


# The default Codex procedure ceiling. It is a runaway guard, set well above real use:
# over the 30 days to 2026-10-02 the costliest ordinary procedure's p90 was $4.30, and
# two sessions stopped at the old $5. Runs admitted earlier keep their pinned $5.
DEFAULT_MAXIMUM = 10 * NANOS_PER_DOLLAR
BEFORE_V5_MAXIMUM = 5 * NANOS_PER_DOLLAR
# A child of a parent budget keeps $5: parent pools (e.g. the organic traffic system's) were
# composed from $5 children, and the parent's maximum bounds the whole run anyway.
CHILD_MAXIMUM = 5 * NANOS_PER_DOLLAR
# Session ceilings by the procedure's output contract. A ceiling also bounds a child funded per
# operation, where each request first reserves `request_maximum` ($1.93 under the v5 contract),
# so it must hold that reservation plus what a usual run spends before its last request. A page
# refresh reads the page's current text, a few positioning files and the style guide, then
# writes one short document; its p90 over six runs was $0.20 (workflow_estimates). Its $3
# leaves $1.07 beside one reservation, about five times that p90. ($1 stopped every refresh the
# organic traffic system started at its first request.)
PROCEDURE_MAXIMUMS = {
    "content-refresh.v1": 3_000_000_000,
    # content.plan_research reads the program's research and the project's files and searches
    # before it plans up to 81 pages; a runaway guard, not an estimate. From content.plan
    # 1.3.0 its competitor research runs four subagents beside the lead, up to five requests
    # in flight (codex_api.PARALLEL_PROCEDURE_CONTRACT), each reserving $1.93 before dispatch:
    # $9.65 held at once, so $12 leaves room for what the run spent before it fanned out.
    "content-plan-portfolio.v1": 12_000_000_000,
}
# Session ceilings by workflow key, for procedures whose output has no validator entry above.
# A validator entry wins; a workflow with neither keeps the default. Like a validator entry, a
# key entry also replaces the $5 child ceiling. Runaway guards, not estimates: about five times
# each workflow's p90 (workflow_estimates), rounded to 3/4/5/6/8/10/12/15 and never below twice
# the most a run has cost at today's rates. Only ceilings other than the $10 default are listed.
PROCEDURE_KEY_MAXIMUMS: dict[str, int] = {
    key: dollars * NANOS_PER_DOLLAR
    for key, dollars in {
        # Daily intelligence's Antigravity judges: about $2 a day observed; one Neon request
        # reserves $2.63, so $15 leaves room for about five in flight.
        "intel.world_judge": 15,
        "intel.client_judge": 15,
        # The weekly update's writer: one Neon session reading a week of data; a runaway guard.
        "client.weekly_update_writer": 10,
        # A post with parallel research subagents: up to eight Neon requests in flight, each
        # reserving $2.63, on top of what the writer has already spent.
        "content.blog_post": 40,
        # Choosing a client's intel sources: an hour of Neon at high effort whose context grows
        # past 300k tokens with every live check and X search it reads. Delegate's first complete
        # run (2026-12-03) had validated both configs and seeded its X List when the $10 default
        # stopped its last turn, before the summary.
        "intel.sources_seed": 50,
        # Writing a client's AI Visibility panel: an hour of Neon reading the client, its site and
        # a few dozen web searches; a runaway guard.
        "organic.ai_visibility_panel": 20,
        "product.deep_dive": 12,
        "qa.product_audit": 12,
        "research.deep_dive": 8,
        "outreach.awesome_lists": 8,
        "growth.free_tool": 8,
        "content.generate": 6,
        "outreach.email_shortlist": 6,
        "organic.mention_backlinks": 6,
        "content.diagram": 6,
        "qa.signup_walkthrough": 5,
        "outreach.newsletter_placements": 5,
        "outreach.syllabus_placement": 5,
        "outreach.podcast_guest": 5,
        "website.change": 4,
        "brand.capture": 4,
        "outreach.community_threads": 4,
        "outreach.speaking_shortlist": 4,
        "product.analytics_brief": 3,
        "product.visitor_journeys": 8,
        "competitor.watch": 3,
        "site.health_improve": 3,
        "outreach.marketplace_listings": 3,
        "outreach.campus_events": 3,
        "competitor.sunset_rescue": 3,
        "growth.signup_source": 3,
        "content.design_md": 3,
        "qa.buyer_trust": 3,
        "growth.framework_starter": 3,
    }.items()
}


def procedure_maximum(definition, *, before_v5=False, child=False, room=None):
    """A procedure's ceiling: its validator's entry, else its workflow key's, else the default
    ($10 root, $5 child, $5 for quotes issued before v5)."""
    validator = definition.get("procedure", {}).get("output", {}).get("validator")
    if validator in PROCEDURE_MAXIMUMS:
        return PROCEDURE_MAXIMUMS[validator]
    # Quotes issued before v5 were priced before key entries existed. An entry above the $10
    # default applies, like the default, only where the project's limits and wallet can cover
    # it; elsewhere the default's own rule keeps old behaviour.
    entry = PROCEDURE_KEY_MAXIMUMS.get(definition.get("key"))
    if (
        entry is not None
        and not before_v5
        and (room is None or entry <= DEFAULT_MAXIMUM or room >= entry)
    ):
        return entry
    if entry is not None and not before_v5 and room is not None and room >= DEFAULT_MAXIMUM:
        # The project's limits or wallet cover more than the default but less than the entry:
        # the run gets what they cover, not a drop back to the default.
        return room
    return BEFORE_V5_MAXIMUM if before_v5 else CHILD_MAXIMUM if child else default_maximum(room)


def default_maximum(room=None):
    """A root run's default ceiling: $10 when the project's limits and wallet can cover it,
    otherwise the earlier $5, so a project or wallet without $10 of room keeps its old
    behaviour (and its old refusals). `room` is None where nothing is admitted (estimates)."""
    if room is not None and room < DEFAULT_MAXIMUM:
        return BEFORE_V5_MAXIMUM
    return DEFAULT_MAXIMUM


def request_maximum(contract):
    """One request's customer liability: the whole context as cache writes, a maximum
    response and one search call. Tin absorbs any supplier excess and stops further calls."""
    return (
        contract["context_window"] * RATE_CARD["standard"]["cache_write"]
        + contract["max_output_tokens"] * RATE_CARD["standard"]["output"]
        + RATE_CARD["web_search_call_nanos"]
    )


def parallel_room(contract):
    """What a parallel contract needs free to run as one: every request it may keep in flight
    reserved at once, and one more for the lead. With less, its requests would starve each
    other for credits, so the run pins the one-request contract instead."""
    return (parallel_requests(contract) + 1) * request_maximum(contract)


def api_terms(
    definition,
    *,
    session_budget=False,
    before_v5=False,
    child=False,
    room=None,
    spend_room=None,
):
    """Terms a new admission pins. `before_v5` rebuilds the terms (v3/v4 contract, $5
    default) that quotes issued before v5 carry, only to honor such a quote while valid.
    `child` is a run funded inside its parent's budget; it keeps the $5 child ceiling.
    `room` is what a root run may still spend (`default_maximum`). `spend_room` is what the
    run can actually reserve now (credits, project limits, its parent's budget); a parallel
    contract needs `parallel_room` of it, else the run works one request at a time."""
    validator = definition.get("procedure", {}).get("output", {}).get("validator")
    terms = {
        "rate_card": RATE_CARD["id"],
        "pricing": RATE_CARD,
        "currency": "USD",
        "definition_sha256": digest(definition),
        "kind": "codex_api",
        "codex_auth": MODE,
        "maximum_nanos": procedure_maximum(definition, before_v5=before_v5, child=child, room=room),
        "request_maximum_nanos": REQUEST_MAXIMUM,
        "request_maximum_input_bytes": REQUEST_INPUT_ENVELOPE,
        "execution_fee_nanos": 0,
        "sandbox_second_nanos": 0,
        "rounding": "half_up_cent_at_root_settlement",
        "failure_policy": "verified_usage; platform_duplicates_and_overages_absorbed",
        "unknown_policy": "pending_up_to_24h_then_unresolved_cost_absorbed",
    }
    # Isolated procedures (e.g. onboarding children) joined the procedure contract on
    # 2026-09-25. Terms already pinned without codex_contract keep the v1 CONTRACT.
    if definition.get("procedure", {}).get("sandbox", {}).get("profile", "default") in {
        "default",
        "isolated",
        "browser",
        "studio",
    }:
        if before_v5:
            contract = DIAGRAM_CONTRACT if validator in DIAGRAM_VALIDATORS else PROCEDURE_CONTRACT
        else:
            contract = procedure_contract(validator)
            if (
                contract == PARALLEL_PROCEDURE_CONTRACT
                and spend_room is not None
                and spend_room < parallel_room(contract)
            ):
                contract = PROCEDURE_CONTRACT_V5
        terms.update(
            codex_contract=contract,
            request_maximum_input_bytes=contract["max_request_bytes"],
            request_maximum_nanos=request_maximum(contract),
        )
    from tin_lite.agent_harness import selection_of

    agent = selection_of(definition)
    if agent is not None:
        return _agent_terms(terms, definition, agent, session_budget=session_budget)
    if definition.get("procedure", {}).get("sandbox", {}).get("profile") == "studio":
        from tin_lite.studio_billing import CARD

        terms.update(studio_pricing=CARD, operations=["codex_api", "tool"])
    procedure = definition.get("procedure", {})
    # Diagrams and Studio keep per-operation funding: their tool operations and image
    # loops are not session-funded. Only the context contract changed for them.
    if (
        session_budget
        and definition.get("executor") == "codex.procedure"
        and procedure.get("sandbox", {}).get("profile", "default")
        in {"default", "isolated", "browser"}
        and validator not in DIAGRAM_VALIDATORS
    ):
        session = SESSION_CONTRACT_V4 if before_v5 else SESSION_CONTRACT
        terms.update(
            funding=SESSION_FUNDING,
            codex_contract=session,
            request_maximum_input_bytes=session["max_request_bytes"],
        )
        terms.pop("request_maximum_nanos")
    return terms


def _agent_terms(terms, definition, agent, *, session_budget):
    """Terms for a procedure another harness runs (agent_harness): its own card and contract,
    the same ceilings, funding and policies as a Codex procedure. Quotes issued before agents
    existed never carry these, so there is no earlier shape to honor."""
    from tin_lite.agent_harness import card_for, contract, request_maximum

    card = card_for(agent)
    session = session_budget and definition.get("executor") == "codex.procedure"
    pinned = contract(agent, session=session)
    terms = {
        **terms,
        "rate_card": card["id"],
        "pricing": card,
        "codex_contract": pinned,
        "request_maximum_input_bytes": pinned["max_request_bytes"],
        "request_maximum_nanos": request_maximum(pinned, card),
    }
    if session:
        terms["funding"] = SESSION_FUNDING
        terms.pop("request_maximum_nanos")
    return terms


def isolated_v1_terms(terms):
    """The pilot v1 shape isolated procedures were quoted with before 2026-09-25.

    Only for honoring an already-issued, unexpired quote; new admissions use v5.
    """
    terms = {key: value for key, value in terms.items() if key != "codex_contract"}
    terms.update(
        request_maximum_input_bytes=REQUEST_INPUT_ENVELOPE,
        request_maximum_nanos=REQUEST_MAXIMUM,
    )
    return terms


def issued_before_isolated_v3(quoted_terms, terms, definition):
    return (
        quoted_terms.get("kind") == "codex_api"
        and "codex_contract" not in quoted_terms
        and "codex_contract" in terms
        and definition.get("procedure", {}).get("sandbox", {}).get("profile") == "isolated"
    )


def price_response(card, record):
    """Only complete, internally consistent supplier facts admit a price."""
    from tin_lite.agent_harness import AGENT_CARDS
    from tin_lite.agent_harness import price_response as price_agent_response

    if card in AGENT_CARDS:
        return price_agent_response(card, record)
    usage = record.get("usage")
    if (
        (card != RATE_CARD and card not in HISTORICAL_RATE_CARDS)
        or record.get("pricing") != card
        or record.get("provider") != card["provider"]
        or record.get("model") != card["model"]
        or record.get("service_tier") != card["service_tier"]
        or record.get("outcome") != "response_received"
        or record.get("endpoint") != "responses"
        or not isinstance(usage, dict)
    ):
        return None
    inputs, outputs, total, searches = (
        usage.get(key)
        for key in ("input_tokens", "output_tokens", "total_tokens", "web_search_calls")
    )
    if any(type(n) is not int or n < 0 for n in (inputs, outputs, total, searches)):
        return None
    if total != inputs + outputs:
        return None
    band = "long_context" if inputs > card["long_context_above_input_tokens"] else "standard"
    model_nanos = token_charge({"codex_api": card[band]}, "codex_api", usage)
    if model_nanos is None:
        return None
    tool_nanos = searches * card["web_search_call_nanos"]
    return model_nanos + tool_nanos, {
        "rate_card": card["id"],
        "basis": "published_api_list_price",
        "provider": card["provider"],
        "model": card["model"],
        "service_tier": card["service_tier"],
        "context_band": band,
        "usage": usage,
        "model_nanos": model_nanos,
        "tool_nanos": tool_nanos,
        "outcome": record["outcome"],
    }
