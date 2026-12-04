"""Daily intelligence's billing: parents buy nothing themselves; their judges are session-funded."""

from __future__ import annotations

from tin_lite import codex_api_pricing
from tin_lite.billing_contracts import receipt_charge
from tin_lite.catalog import BUILTIN_WORKFLOWS
from tin_lite.service_pricing import (
    NANOS_PER_DOLLAR,
    PARENT_EXECUTORS,
    X_READ_PRICING,
    service_terms,
)


def definition(key):
    return next(b for b in BUILTIN_WORKFLOWS if b.key == key).definition


def test_the_world_parent_is_a_fifteen_dollar_spending_parent():
    terms = service_terms(definition("intel.world"))
    assert terms["kind"] == "parent" and terms["operations"] == []
    assert terms["maximum_nanos"] == 15 * NANOS_PER_DOLLAR
    assert "external_api_funding" not in terms
    assert {"intel.world", "intel.daily"} <= PARENT_EXECUTORS


def test_x_list_pages_are_free_now_and_runs_that_paid_keep_their_price():
    terms = service_terms({"executor": "intel.daily", "key": "intel.daily"})
    assert "external_api_funding" not in terms
    assert terms["kind"] == "parent" and terms["operations"] == ["tool"]
    assert terms["maximum_nanos"] == 15 * NANOS_PER_DOLLAR
    # Lists are read through Tin's X web session: a new run pins no X price.
    assert "x_read_pricing" not in terms
    page = {
        "run_id": "r",
        "provider": "x",
        "category": "tool",
        "endpoint": "lists/tweets",
        "outcome": "response_received",
        "usage": {"posts_returned": 100},
    }
    assert receipt_charge(terms, "tool", page) is None
    # A run pinned while pages were bought from X's API is still charged at its price.
    paid = {**terms, "x_read_pricing": X_READ_PRICING}
    amount, observation = receipt_charge(paid, "tool", page)
    assert amount == NANOS_PER_DOLLAR // 2  # $0.005 a post
    assert observation["basis"] == "pinned_unit_price" and observation["posts_returned"] == 100
    # Unknown outcomes and unreadable counts are never priced, so they stay pending.
    assert receipt_charge(paid, "tool", {**page, "outcome": "unconfirmed"}) is None
    assert receipt_charge(paid, "tool", {**page, "usage": {"posts_returned": "100"}}) is None
    # Other runs' terms don't price X at all.
    world = service_terms(definition("intel.world"))
    assert receipt_charge(world, "tool", page) is None


def test_both_judges_have_a_fifteen_dollar_session_ceiling():
    for key in ("intel.world_judge", "intel.client_judge"):
        assert codex_api_pricing.PROCEDURE_KEY_MAXIMUMS[key] == 15 * NANOS_PER_DOLLAR


def test_choosing_sources_has_a_fifty_dollar_session_ceiling():
    assert codex_api_pricing.PROCEDURE_KEY_MAXIMUMS["intel.sources_seed"] == 50 * NANOS_PER_DOLLAR
