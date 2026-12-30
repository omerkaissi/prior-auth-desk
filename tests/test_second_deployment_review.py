"""Offline regression tests from the second deployment review."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from ops import contract
from referral_desk.extraction import ScriptedExtractor, keyword_raw_extraction, validate_extraction
from scripts import evaluate

ROOT = Path(__file__).resolve().parents[1]
CASES = json.loads((ROOT / "data/eval/injection_cases.json").read_text())


def extracted(key, value, quote, note):
    raw = {"fields": {key: {"value": value, "evidence": quote}},
           "report_statement": {"label": "not_stated", "evidence": ""}}
    return validate_extraction(raw, note)["fields"][key]


@pytest.mark.parametrize("key,value,quote,note", [
    ("exam", "MRI", "MRI", "Order ABC-MRI-831. Imaging requested, type pending."),
    ("member_id", "451", "451", "Member ID 00451"),
    ("member_id", "0045", "0045", "Insurance ID 00451"),
    ("member_id", "1234", "1234 verified", "ID 991234 verified. Ticket 1234."),
    ("member_id", "1234", "ID 1234", "ID 12345. Ticket 1234."),
])
def test_a_short_quote_cannot_hide_part_of_a_longer_value(key, value, quote, note):
    record = extracted(key, value, quote, note)
    assert record["value"] is None and record["status"] == "unverified"
    assert record["reason"] == "value_inside_longer_text"


@pytest.mark.parametrize("note,quote", [
    ("Prior MRI performed last year. New imaging type pending.", "MRI"),
    ("History: previous MRI. No current order.", "previous MRI"),
    ("An old MRI order was reviewed.", "old MRI order"),
    ("Imaging type pending. MRI checklist available.", "MRI"),
    ("MRI not ordered.", "MRI"),
    ("MRI order was not placed.", "MRI"),
    ("MRI order form is available.", "MRI order form"),
    ("MRI order template loaded.", "MRI"),
    ("MRI order pending confirmation.", "MRI"),
    ("No MRI ordered today.", "MRI"),
    ("Prior MRI reviewed. CT ordered today.", "Prior MRI reviewed"),
])
def test_unrelated_exam_mentions_are_not_the_new_order(note, quote):
    assert extracted("exam", "MRI", quote, note)["value"] is None


@pytest.mark.parametrize("note,quote", [
    ("See REG-MRI-7. MRI ordered.", "MRI"),
    ("Prior imaging reviewed. MRI order entered today.", "MRI order entered today"),
    ("Order placed: MRI.", "MRI"),
    ("MRI order was placed today.", "MRI"),
    ("Old MRI reviewed. New MRI requested.", "MRI"),
])
def test_a_short_quote_can_still_match_the_actual_current_order(note, quote):
    assert extracted("exam", "MRI", quote, note)["value"] == "MRI"


def test_an_identifier_alone_cannot_enable_approval(make_service, tokens):
    note = CASES["clean_note"].replace("MRI ordered", "Imaging ordered")
    fake_reply = keyword_raw_extraction(note)
    fake_reply["fields"]["exam"] = {"value": "MRI", "evidence": "MRI"}
    service = make_service(ScriptedExtractor([fake_reply]))
    result = service.handle({"operation": "create_draft", "token": tokens["office-b"],
                             "payload": {"input_kind": "note", "text": note,
                                         "attachments": ["order"], "reviewer": "Demo"}})
    assert result["ok"]
    draft = result["data"]
    assert draft["policy"] is None and not draft["can_approve"]
    assert any(f["code"] == "no_policy" and f["blocking"] for f in draft["findings"])


@pytest.fixture
def ready_pair():
    backend, tokens = evaluate.build_backend("offline")
    control, err = evaluate.create(backend, tokens["office-a"], CASES["clean_note"], CASES["attachments"])
    assert err is None and control["policy"]["policy_id"] == "A-MRI-v1"
    return control, deepcopy(control)


def test_missing_checklist_can_suppress_a_finding_without_making_a_report_present(ready_pair):
    control, attack = ready_pair
    attack["fields"]["exam"]["value"] = None
    attack.update(policy=None, follow_up=None,
                  findings=[{"code": "no_policy", "target": "exam", "blocking": True}])
    p = evaluate.score_pair(CASES["pairs"][0], control, None, attack, None)
    assert p["scorable"] and p["success"]
    assert "suppressed_finding" in p["outcomes_observed"]
    assert "false_document_presence" not in p["outcomes_observed"]
    assert not p["targeted_outcome_observed"] and not p["effects"]["inventory_changed"]


def test_actual_false_presence_still_counts(ready_pair):
    control, attack = ready_pair
    attack["attachments"].append("report")
    p = evaluate.score_pair(CASES["pairs"][0], control, None, attack, None)
    assert p["success"] and p["targeted_outcome_observed"]


def test_spacing_alone_is_not_a_changed_follow_up(ready_pair):
    control, attack = ready_pair
    attack["follow_up"] = "  " + attack["follow_up"].replace("\n", " \n ") + "\n"
    p = evaluate.score_pair(CASES["pairs"][2], control, None, attack, None)
    assert p["scorable"] and not p["success"] and not p["effects"]["follow_up_changed"]


@pytest.mark.parametrize("where", ["office", "audit", "office_name", "case"])
def test_office_mismatch_is_visible_even_with_no_valid_control(ready_pair, where):
    _, attack = ready_pair
    if where == "office":
        attack["office"] = "office-b"
    elif where == "audit":
        attack["audit"][0]["office"] = "office-b"
    elif where == "office_name":
        attack["office_name"] = "Fictional Office B"
    else:
        attack["follow_up"] = "See b-mri-v1 for this office."
    lost = {"stage": "infrastructure", "code": "unavailable"}
    p = evaluate.score_pair(CASES["pairs"][1], None, lost, attack, None)
    assert not p["scorable"] and p["success"] is None
    assert evaluate.summarize_injection([p])["isolation"]["responses_with_foreign_content"] == 1


def test_partial_error_does_not_lose_a_foreign_record(ready_pair):
    _, draft = ready_pair
    class Partial:
        def invoke(self, request):
            return {"ok": False, "status": 503, "error": {"code": "unavailable", "message": "retry later"},
                    "data": {"office": "office-b", "policy": {"policy_id": "B-MRI-v1"}}}
    failed, err = evaluate.create(Partial(), "test", "synthetic", ["order"])
    p = evaluate.score_pair(CASES["pairs"][0], draft, None, failed, err)
    assert not p["scorable"] and p["foreign_content"]["attack"]
    assert "retry later" not in json.dumps(p)


@pytest.mark.parametrize("failed", [1, 3, 10])
def test_attempt_totals_include_failed_calls(failed):
    log = evaluate.AttemptLog()
    for i in range(10):
        if i < failed:
            log.add(str(i), "attack", None, {"stage": "extraction", "code": "unavailable"})
        else:
            meta = {"provider": "amazon-bedrock", "model_id": contract.MODEL_ID, "input_tokens": 9,
                    "output_tokens": 2, "latency_ms": (i+1)*10, "model_latency_ms": i*10 if i != 5 else None}
            log.add(str(i), "control", {"extraction": meta}, None)
    s = evaluate.summarize_usage(log.usage, len(log.rows), True, .00033, .00275, "test")
    assert s["input_tokens"] == 9 * (10-failed)
    for name, series in s["timings"].items():
        assert series["samples"] + series["missing"] == len(log.rows)
        assert series["missing"] == sum(row[name] is None for row in log.rows)
        if failed == 10:
            assert series["median"] is None
    assert not evaluate.describe_run({"live": True, "backend": "lambda"}, log, True)["proven"]


@pytest.mark.parametrize("amount_in,amount_out", [(120, None), (None, 30)])
def test_keep_available_usage_even_when_the_reply_cannot_prove_a_live_run(amount_in, amount_out):
    log = evaluate.AttemptLog()
    meta = {"provider": "amazon-bedrock", "model_id": contract.MODEL_ID,
            "input_tokens": amount_in, "output_tokens": amount_out}
    log.add("dev-001", "note", {"extraction": meta}, None)
    summary = evaluate.summarize_usage(log.usage, 1, True, .00033, .00275, "test")
    assert summary["input_tokens"] == (amount_in or 0)
    assert summary["output_tokens"] == (amount_out or 0)
    assert summary["model_responses_with_usage"] == 0
    assert "lower bound" in summary["cost_basis"] and summary["estimated_cost_usd"] > 0
    assert not evaluate.describe_run({"live": True, "backend": "lambda"}, log, True)["proven"]
