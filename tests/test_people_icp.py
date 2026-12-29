"""Fit from 0 to 100: the model picks levels, code adds them up."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from test_linkedin_engagers import answered

from tin_lite import people_icp

PROFILES = ["Software founders", "Service agencies"]


def kept(output):
    found = people_icp.values(output, PROFILES)
    return None if found is None else {value.field: value for value in found}


@pytest.mark.parametrize(
    ("parts", "fit"),
    [
        ((5, 4, 3, 3, 4), 100),
        ((5, 4, 0, 0, 0), 90),
        # Every small thing together is worth one step of role or company, never more.
        ((4, 3, 3, 3, 3), 79),
        ((4, 3, 3, 3, 4), 80),
        ((4, 4, 0, 0, 0), 80),
        ((3, 4, 0, 0, 0), 70),
        ((1, 1, 0, 0, 0), 20),
        ((0, 4, 3, 3, 3), 0),
        ((5, 0, 3, 3, 3), 0),
    ],
)
def test_role_and_company_decide_the_tens_and_the_rest_break_ties(parts, fit):
    names = ("role", "company", "size", "likeness", "signals")
    assert people_icp.points(dict(zip(names, parts, strict=True))) == fit


def test_the_bands_and_the_numbers_a_person_can_give():
    assert [people_icp.band(n) for n in (100, 80, 79, 70, 69, 1, 0, None)] == [
        "strong",
        "strong",
        "good",
        "good",
        "weak",
        "weak",
        "out",
        None,
    ]
    assert people_icp.fit_text(87) == "87 · Strong fit" and people_icp.fit_text(None) == ""
    assert all(people_icp.on_scale(n) for n in (*people_icp.BY_HAND, 5, 100))
    # 1 to 4 was the scale before: nobody's 4 is taken for a 4 out of 100.
    assert not any(people_icp.on_scale(n) for n in (1, 2, 3, 4, 101, -1, 87.0, "87", True, None))


def test_an_answer_becomes_a_fit_with_its_parts():
    found = kept(
        answered(
            87,
            reason="Owns finance at a fitting firm.",
            icp="Service agencies",
            sources=["https://acme.test/about", "not a page"],
        )
    )
    assert found["icp"].value == "Service agencies"
    fit = found["fit_score"]
    assert fit.value == 87 and fit.reason == "Owns finance at a fitting firm."
    assert fit.detail["parts"] == {
        "role": 5,
        "company": 3,
        "size": 3,
        "likeness": 3,
        "signals": 1,
    }
    assert fit.detail["why"]["role"] == "Their job"
    assert fit.detail["why"]["likeness"] == "industry, ownership, region"
    assert fit.detail["sources"] == ["https://acme.test/about"]


def test_a_plausible_but_unusable_answer_is_no_rating():
    good = answered(87)
    for bad in (
        None,
        "87",
        {},
        {**good, "reason": " "},
        # A level that isn't on the scale, and half an answer.
        {**good, "role": {"level": 9, "why": ""}},
        {**good, "company": {"level": None, "why": "Unknown."}},
        {**good, "role": 87, "company": 4.0},
    ):
        assert kept(bad) is None


def test_what_can_be_read_of_an_answer_counts():
    good = answered(89)
    # A tie-breaker that can't be read is worth nothing; the rest stands.
    assert kept({**good, "size": 7, "likeness": None, "signals": "many"})["fit_score"].value == 80
    # One of the two is enough to rule someone out.
    out = {**good, "role": {"level": 0, "why": "Sells to you."}, "company": None}
    assert kept(out)["fit_score"].value == 0
    # Only the profiles the ICP has.
    assert kept({**good, "icp": "Dentists"})["icp"].value == "none"
    # Signals past the fourth, and one named twice, don't add up.
    named = {**good, "signals": ["PE-owned", "PE-owned", "New CFO", "Hiring", "Expanding", "Big"]}
    assert kept(named)["fit_score"].detail["parts"]["signals"] == 4
    # With nothing to judge there is no number, and the reason says so.
    nothing = {
        **good,
        "reason": "No job known.",
        "role": {"level": None, "why": ""},
        "company": {"level": None, "why": ""},
    }
    found = kept(nothing)["fit_score"]
    assert found.value is None and found.reason == "No job known."


def test_a_trigger_needs_a_page_and_a_day_that_has_come():
    today = datetime.now(UTC).date()
    page = "https://acme.test/jobs/1"
    found = people_icp.clean_triggers(
        [
            {"what": "Hiring a controller", "on": today.isoformat(), "url": page},
            {"what": "New site", "on": (today + timedelta(days=9)).isoformat(), "url": page},
            {"what": "Raised a round", "on": "last week", "url": page},
            {"what": "Heard they are growing", "on": "", "url": ""},
            {"what": "", "on": "", "url": page},
            "Funding",
            {"what": "A fourth", "on": "", "url": page},
        ]
    )
    assert found == [
        {"what": "Hiring a controller", "on": today.isoformat(), "url": page},
        {"what": "New site", "on": "", "url": page},
        {"what": "Raised a round", "on": "", "url": page},
    ]
    assert people_icp.clean_triggers("none") == []
    # News about another company they run says which; "" is their own.
    given = {"what": "Launched Sidecar", "on": "", "url": page}
    assert people_icp.clean_triggers(
        [{**given, "elsewhere": " Sidecar "}, {**given, "elsewhere": ""}]
    ) == [{**given, "elsewhere": "Sidecar"}, given]
    value = kept(answered(87, triggers=found))["company_trigger"]
    assert value.value.startswith("Hiring a controller (") and value.detail["triggers"] == found
    # The next rating found none: the old news goes.
    assert kept(answered(87))["company_trigger"].value is None


def test_the_rater_is_asked_for_levels_and_told_what_never_moves_them():
    text = people_icp.instructions(PROFILES)
    for levels in (people_icp.ROLE, people_icp.COMPANY, people_icp.SIZE):
        assert all(f"{n}  {said}" in text for n, said in levels.items())
    assert "What they did never raises or lowers a level" in text
    assert "Never add the numbers up" in text
    asked = people_icp.schema(PROFILES)
    assert "fit" not in asked["properties"] and "triggers" in asked["required"]


@pytest.mark.parametrize(
    ("text", "sent"),
    [
        ("Write to ann.lee@acme.test", "Write to [address at acme.test]"),
        ("Call +1 (512) 555-0142 or 512-555-0143", "Call [phone number] or [phone number]"),
        ("acme.test/invite?token=SECRET now", "acme.test/invite now"),
        ("https://acme.test/a?k=1", "https://acme.test/a"),
        ("the rb2b_visitors tag", "the the identification service_visitors tag"),
        # Numbers that are facts about a company stay.
        ("10,000-50,000 people, $250M in 2026-12-01", "10,000-50,000 people, $250M in 2026-12-01"),
        ("Q3?maybe", "Q3?maybe"),
    ],
)
def test_nothing_private_reaches_a_model_that_searches_the_web(text, sent):
    read = json.loads(people_icp.model_text({"note": [text]}))
    assert read == {"note": [sent]}
