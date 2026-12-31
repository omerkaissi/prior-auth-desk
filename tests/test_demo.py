"""Parity and isolation for the portable demo. These tests never contact AWS."""

import base64
import hashlib
import re
from functools import lru_cache
from itertools import product

import pytest

from referral_desk.extraction import KeywordExtractor
from referral_desk.service import Service
from referral_desk.store import InMemoryStore
from scripts import build_demo


@lru_cache
def catalog():
    return build_demo.make_catalog()


def test_embedded_results_are_current_and_deterministic():
    checked_in = (build_demo.WEB / "demo-data.js").read_text(encoding="utf-8")
    assert checked_in == build_demo.catalog_script(), "Regenerate the synthetic cases with scripts/build_demo.py"
    assert checked_in == build_demo.catalog_script()
    assert set(catalog()["cases"]) == {"001", "002"}
    assert set(catalog()["policies"]) == {"office-a", "office-b"}


def test_bundle_is_self_contained_and_has_no_business_client():
    html = build_demo.standalone_html(build_demo.catalog_script())
    assert "Synthetic data only" in html
    assert "connect-src 'none'" in html and "default-src 'none'" in html
    assert not re.search(r'<(?:link|script|img)\b[^>]*(?:src|href)="(?!data:)', html)
    for forbidden in ("X-Office-Token", "token-input", "/api/", "fetch(", "localStorage",
                      "sessionStorage", "document.cookie", "indexedDB", "XMLHttpRequest", "sendBeacon"):
        assert forbidden not in html
    for tag, expected in (("script", 3), ("style", 1)):
        blocks = re.findall(f"<{tag}>(.*?)</{tag}>", html, re.DOTALL)
        assert len(blocks) == expected
        for block in blocks:
            digest = base64.b64encode(hashlib.sha256(block.encode()).digest()).decode()
            assert f"'sha256-{digest}'" in html


@pytest.mark.parametrize("office,case_id,mask", list(product(build_demo.OFFICES, build_demo.SAMPLES, range(8))))
def test_every_demo_outcome_matches_a_signed_in_draft(registry, tokens, office, case_id, mask):
    local_service = Service(InMemoryStore(), KeywordExtractor(), registry)
    data = catalog()
    case = data["cases"][case_id]
    attachments = [doc for bit, doc in enumerate(("order", "report")) if mask & (1 << bit)]

    def call(operation, **payload):
        result = local_service.handle({
            "operation": operation, "token": tokens[office], "payload": {**payload, "reviewer": "Test reviewer"},
        })
        assert result["ok"], result.get("error")
        return result["data"]

    draft = call("create_draft", input_kind="note", text=case["source"]["text"], attachments=case["attachments"])
    assert draft["fields"] == case["fields"]
    assert draft["report_statement"] == case["report_statement"]
    assert draft["attachments"] == case["order"]["attachments"]
    facility = build_demo.FACILITIES[1] if mask & 4 else None
    if draft["fields"]["facility"]["value"] != facility or draft["attachments"] != attachments:
        draft = call("edit_draft", draft_id=draft["draft_id"], base_version=1,
                     fields={"facility": facility}, attachments=attachments)
    result = case["checks"][office][mask]
    findings = [data["messages"][index] for index in result["findings"]]
    follow_up = data["messages"][result["follow_up"]] if result["follow_up"] is not None else None
    assert draft["findings"] == findings
    assert draft["blocking"] == any(finding["blocking"] for finding in findings)
    assert draft["follow_up"] == follow_up
    assert draft["policy"] == data["policies"][office]
    assert draft["form_locations"] == data["locations"]
