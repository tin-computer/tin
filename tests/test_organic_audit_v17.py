"""Audit policy v17 adds one site check: an indexable page with no canonical tag.

It reads nothing new: every policy since v10 already saves each page's canonical count. v16 is
deployed, so its policy, instructions and schemas stay exactly as main shipped them, and a run
pinned to it makes none of the new finding. Every check runs on synthetic pages.
"""

from __future__ import annotations

import pytest
from test_organic_audit_angles import BASE, HOST, facts, ids

from tin_lite import technical_batch as rules
from tin_lite import technical_site_rules as site_rules
from tin_lite.catalog import BUILTIN_WORKFLOWS
from tin_lite.organic_audit import (
    AUDIT_POLICY,
    SITE_EVIDENCE_POLICY_KEYS,
    V16_AUDIT_POLICY,
    audit_policy,
    digest,
)
from tin_lite.organic_audit_ai import ai_contract, ai_schemas
from tin_lite.organic_audit_checks import SiteView, site_findings
from tin_lite.organic_audit_completion import NEUTRAL_KEYS
from tin_lite.organic_audit_site import parse_robots
from tin_lite.technical_repair_plan import REPAIRS, classify
from tin_lite.website_change import SOURCES

V16 = "organic-audit-v16"
V17 = "organic-audit-v17"
CHECK = "indexation.canonical_missing"
# What main shipped for v16 at 9dd8ebb8, before v17 existed.
V16_POLICY_DIGEST = "4ea692b9b5cf10dcaa2c06b37b4471869c8adfb9cd350e5333b5ae4cb5d2b43d"
V16_CONTRACT_DIGEST = "5cb54dc5c922fc65c396978744a3ddf0242828381e19957240a56b6d349e6148"
V16_SCHEMAS_DIGEST = "9697781502162fb2f38dfa57224b8dd1b521a1a7b93633c68aa5b68fdaa5a878"
URL = f"{BASE}/guide"


def html(head: str = "") -> str:
    return (
        '<!doctype html>\n<html lang="en">\n<head>\n<title>Guide to planning</title>\n'
        f"{head}</head>\n<body>\n<h1>Guide</h1>\n<p>Plain words.</p>\n</body>\n</html>\n"
    )


def canonical(href: str) -> str:
    return f'<link rel="canonical" href="{href}">\n'


def view(pages, *, canonical_missing=True, robots="User-agent: *\nAllow: /\n") -> SiteView:
    return SiteView(
        host=HOST,
        hosts=(HOST,),
        site={
            "files": {
                "status": "observed",
                "robots": {"status": "observed", **parse_robots(robots)},
                "sitemaps": {"files": [], "urls": []},
            },
            "pages": pages,
        },
        crawl_pages=[],
        search_pages=[],
        search_queries=[],
        canonical_missing=canonical_missing,
    )


def finding(site_view: SiteView) -> dict | None:
    found = site_findings(site_view, home=f"{BASE}/", pagespeed={"status": "not_configured"})
    return next((item for item in found if item["check_id"] == CHECK), None)


def test_v16_is_exactly_what_main_shipped():
    v16 = audit_policy(V16)
    assert v16 is V16_AUDIT_POLICY
    assert digest(v16) == V16_POLICY_DIGEST
    assert digest(ai_contract(V16)) == V16_CONTRACT_DIGEST
    assert digest(ai_schemas(V16)) == V16_SCHEMAS_DIGEST


def test_v17_is_the_default_and_only_adds_one_site_evidence_setting():
    assert AUDIT_POLICY["version"] == V17 and audit_policy() is AUDIT_POLICY
    assert {k: v for k, v in AUDIT_POLICY.items() if k != "version"} == {
        **{k: v for k, v in V16_AUDIT_POLICY.items() if k != "version"},
        "canonical_missing": True,
    }
    # Site evidence never changes how an answer is asked or graded, so a completion may cross.
    assert "canonical_missing" in SITE_EVIDENCE_POLICY_KEYS
    assert {k: v for k, v in AUDIT_POLICY.items() if k not in NEUTRAL_KEYS} == {
        k: v for k, v in V16_AUDIT_POLICY.items() if k not in NEUTRAL_KEYS
    }
    assert ai_contract(V17) == ai_contract(V16) and ai_schemas(V17) == ai_schemas(V16)
    workflow = next(w for w in BUILTIN_WORKFLOWS if w.key == "organic.audit")
    assert workflow.version_label == "0.13.0"
    assert workflow.definition["audit_policy"] == AUDIT_POLICY


def test_indexable_pages_with_no_canonical_are_one_finding():
    pages = [
        facts("/", html().encode()),
        facts("/guide", html().encode()),
        facts("/pricing", html(canonical(f"{BASE}/pricing")).encode()),
    ]
    found = finding(view(pages))
    assert found["urls"] == [f"{BASE}/", f"{BASE}/guide"]
    # The published audit names the repair plan's place for it (website.change) from this.
    assert found["next_action"] == "technical_fix" and found["status"] == "review"
    assert found["evidence"][0] == "Open to indexing with no canonical link tag: 2 pages."


def test_a_run_pinned_to_v16_makes_no_such_finding():
    assert finding(view([facts("/guide", html().encode())], canonical_missing=False)) is None


CASES = {
    "none": ("", True),
    "itself": (canonical(URL), False),
    "relative to itself": (canonical("/guide"), False),
    # Another page as canonical is indexation.canonical_elsewhere's finding, not this one.
    "another page": (canonical(f"{BASE}/other"), False),
    "noindex": ('<meta name="robots" content="noindex">\n', False),
}


@pytest.mark.parametrize("case", CASES)
def test_the_audit_and_the_fix_agree_on_which_pages_lack_a_canonical(case):
    head, flagged = CASES[case]
    page = html(head)
    assert (finding(view([facts("/guide", page.encode())])) is not None) == flagged
    if case != "noindex":  # The fix and the live check judge the tag, not indexability.
        assert site_rules.page_needs("html_add_canonical", page, URL) == flagged
    if case in {"itself", "relative to itself"}:
        assert rules.page_fixed("has_canonical", page, URL, {}, hosts=[HOST])
    if case in {"none", "another page"}:
        assert not rules.page_fixed("has_canonical", page, URL, {}, hosts=[HOST])


def test_pages_closed_to_search_and_sign_in_pages_are_left_out():
    closed = view([facts("/guide", html().encode())], robots="User-agent: *\nDisallow: /guide\n")
    assert finding(closed) is None
    assert finding(view([facts("/login", html().encode())])) is None
    assert CHECK not in ids(
        site_findings(view([]), home=f"{BASE}/", pagespeed={"status": "not_configured"})
    )


def test_the_fix_adds_one_self_canonical_and_nothing_else():
    before, after = html(), html(canonical(URL))
    site_rules.verify_html_change(before, after, "html_add_canonical", URL)
    site_rules.verify_html_change(before, html(canonical("/guide")), "html_add_canonical", URL)
    with pytest.raises(ValueError, match="page itself"):
        site_rules.verify_html_change(
            before, html(canonical(f"{BASE}/other")), "html_add_canonical", URL
        )
    with pytest.raises(ValueError, match="page itself"):
        site_rules.verify_html_change(
            before, html(canonical("https://other.example/guide")), "html_add_canonical", URL
        )
    with pytest.raises(ValueError, match="Only the canonical link"):
        site_rules.verify_html_change(
            before, after.replace("Plain words.", "New words."), "html_add_canonical", URL
        )
    with pytest.raises(ValueError, match="already names a canonical"):
        site_rules.verify_html_change(
            html(canonical(f"{BASE}/other")), after, "html_add_canonical", URL
        )
    with pytest.raises(ValueError, match="exactly one canonical"):
        site_rules.verify_html_change(
            before, html(canonical(URL) + canonical(URL)), "html_add_canonical", URL
        )


def test_the_new_check_has_a_place_in_the_repair_plan_and_in_website_change():
    assert classify(CHECK) == "fix"
    repair = REPAIRS[CHECK]
    assert (repair.kind, repair.group, repair.live) == (
        "html_add_canonical",
        "indexing",
        "has_canonical",
    )
    assert repair.decision is None
    assert "html_add_canonical" in SOURCES["audit"]
    assert "html_add_canonical" in rules.STRICT_HTML
    assert "has_canonical" in rules.PAGE_PREDICATES
