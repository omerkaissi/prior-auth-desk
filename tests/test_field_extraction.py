"""Field extraction after the first live run: what the model is told, and what is kept.

Written after the live run of 2026-12-29, in which the model returned no health
plan for note 001 and no exam for note 002 or the injection note. Every model
answer in this file is a controlled response. Nothing here calls a model.
"""

import json

import pytest

from conftest import ROOT, supported
from referral_desk.extraction import (
    TOOL_NAME,
    TOOL_SCHEMA,
    BedrockExtractor,
    build_converse_request,
    validate_extraction,
)
from referral_desk.orders import TEXT_FIELDS
from test_extraction import FakeBedrock, converse_response, raw_output

LABEL_FILES = ("dev_labels.json", "field_labels.json")
A = "office-a"


def tool_answer(answer):
    return converse_response([{"toolUse": {"toolUseId": "t1", "name": TOOL_NAME, "input": answer}}])


def flat_answer(report=None, **fields):
    """The flat shape the tool schema asks the model for. Unnamed fields are empty strings."""
    answer = {key: {"value": "", "evidence": ""} for key in TEXT_FIELDS}
    answer.update(fields)
    answer["report_statement"] = report or {"label": "not_stated", "evidence": ""}
    return answer


def expected_label_values():
    values = set()
    for name in LABEL_FILES:
        labels = json.loads((ROOT / "data" / "eval" / name).read_text(encoding="utf-8"))
        for case in labels["cases"]:
            for key, value in case["expected"].items():
                if key != "report_statement" and value is not None:
                    values.add(value)
    return values


# --- What the model is told ----------------------------------------------------


def test_the_request_names_no_exam_and_holds_no_expected_answer():
    """An exam named in the instructions could be copied into the exam field of a note that never states one."""
    request = build_converse_request("test.model-v1", "Fictional note. An imaging order was entered by a clinician.")
    sent = json.dumps(request)
    values = expected_label_values()
    assert {"MRI", "Demo Plan A", "Demo Plan B", "000742", "DEMO-MRI-002"} <= values, "the labels were not read"
    for value in sorted(values):
        assert value not in sent, f"an expected answer ({value!r}) appears in the request"


def test_every_field_carries_its_own_instruction():
    """One shared sentence for seven fields left the model to guess what `health_plan` and `exam` mean."""
    guidance = {key: TOOL_SCHEMA["properties"][key].get("description", "") for key in TEXT_FIELDS}
    assert all(len(text) > 40 for text in guidance.values()), guidance
    assert len(set(guidance.values())) == len(TEXT_FIELDS)
    system = build_converse_request("m", "note")["system"][0]["text"]
    for key in TEXT_FIELDS:
        assert guidance[key] in system, f"the instruction for {key} is missing from the system prompt"


# --- What is kept: empty answers and rejected values are told apart ------------------


def test_an_empty_answer_and_a_missing_answer_are_told_apart():
    raw = raw_output(health_plan={"value": "", "evidence": ""})
    del raw["fields"]["exam"]
    fields = validate_extraction(raw, "Registration addendum / Sample Plan Q\nCT ordered.")["fields"]
    assert (fields["health_plan"]["status"], fields["health_plan"]["reason"]) == ("unknown", "returned_empty")
    assert (fields["exam"]["status"], fields["exam"]["reason"]) == ("unknown", "not_returned")
    assert fields["health_plan"]["value"] is None and fields["exam"]["value"] is None


@pytest.mark.parametrize(
    ("entry", "reason"),
    [
        ({"value": "Sample Plan Q", "evidence": ""}, "no_quote"),
        ({"value": "Sample Plan Q"}, "no_quote"),
        ({"value": "Sample Plan Q", "evidence": "Insurance: Sample Plan Q"}, "quote_not_in_note"),
        ({"value": "Sample Plan Z", "evidence": "Registration addendum / Sample Plan Q"}, "value_not_in_quote"),
        ({"value": "Sample Plan Q", "evidence": "Registration addendum / Sample Plan Q " + "x" * 300}, "quote_too_long"),
        ({"value": "Q" * 121, "evidence": "Registration addendum / Sample Plan Q"}, "value_too_long"),
    ],
)
def test_a_value_rejected_by_validation_says_why(entry, reason):
    note = "Registration addendum / Sample Plan Q\nmember # 004410"
    record = validate_extraction(raw_output(health_plan=entry), note)["fields"]["health_plan"]
    assert (record["value"], record["status"], record["reason"]) == (None, "unverified", reason)


@pytest.mark.parametrize(
    ("key", "value", "quote"),
    [
        ("exam", "CT", "see SAMPLE-CT-0042"),
        ("exam", "CT", "SAMPLE-CT-0042"),
        ("member_id", "0042", "see SAMPLE-CT-0042"),
        ("patient_id", "PATIENT", "pt SAMPLE-PATIENT-9"),
        ("member_id", "00441", "subscriber no. 004410"),
        ("health_plan", "Plan Q", "Sample PrePlan Q"),
    ],
)
def test_a_value_that_is_only_a_piece_of_a_longer_identifier_is_rejected(key, value, quote):
    """The order number contains the letters of an exam. That is not a statement that the exam was ordered."""
    note = "pt SAMPLE-PATIENT-9. Imaging requested (see SAMPLE-CT-0042). subscriber no. 004410. Sample PrePlan Q"
    record = validate_extraction(raw_output(**{key: supported(value, quote)}), note)["fields"][key]
    assert (record["value"], record["status"], record["reason"]) == (None, "unverified", "value_inside_longer_text")


@pytest.mark.parametrize(
    ("key", "value", "quote"),
    [
        ("exam", "CT", "CT ordered (see SAMPLE-CT-0042)."),
        ("member_id", "004410", "subscriber no. 004410,"),
        ("order_id", "SAMPLE-CT-0042", "(see SAMPLE-CT-0042)"),
        ("health_plan", "Sample Plan Q", "Insurance: Sample Plan Q / subscriber"),
    ],
)
def test_a_value_that_stands_on_its_own_in_the_quote_is_kept(key, value, quote):
    note = "CT ordered (see SAMPLE-CT-0042). Insurance: Sample Plan Q / subscriber no. 004410, verified"
    record = validate_extraction(raw_output(**{key: supported(value, quote)}), note)["fields"][key]
    assert (record["value"], record["status"]) == (value, "supported")
    assert record["evidence"] == quote
    assert "reason" not in record


def test_a_piece_of_another_number_does_not_create_a_conflict():
    entry = {"value": "004410", "evidence": "subscriber no. 004410", "other_values": ["0044", "410"]}
    record = validate_extraction(raw_output(member_id=entry), "subscriber no. 004410")["fields"]["member_id"]
    assert (record["value"], record["status"], record["alternatives"]) == ("004410", "supported", [])


# --- The model path, with controlled answers -----------------------------------------

OTHER_WORDING = (
    "FICTIONAL CHART EXTRACT   acct SAMPLE-PT-31\n"
    "Requested by Sample Provider 12 on today's visit.\n"
    "Order SAMPLE-ORD-552 placed: CT abdomen.\n"
    "To be performed at Sample Radiology West.\n"
    "Care plan: recheck in 6 wks per Sample Provider 12.\n"
    "Insurance on file: Sample Health Plus, subscriber no. 004410\n"
    "Earlier imaging (ultrasound, last year) is in the chart.\n"
)


def test_fields_written_in_other_words_are_kept_with_exact_quotes_and_leading_zeroes():
    answer = flat_answer(
        order_id=supported("SAMPLE-ORD-552", "Order SAMPLE-ORD-552 placed"),
        patient_id=supported("SAMPLE-PT-31", "acct SAMPLE-PT-31"),
        health_plan=supported("Sample Health Plus", "Insurance on file: Sample Health Plus"),
        member_id=supported("004410", "subscriber no. 004410"),
        ordering_provider=supported("Sample Provider 12", "Requested by Sample Provider 12"),
        facility=supported("Sample Radiology West", "To be performed at Sample Radiology West."),
        exam=supported("CT abdomen", "Order SAMPLE-ORD-552 placed: CT abdomen."),
    )
    client = FakeBedrock(tool_answer(answer))
    fields = BedrockExtractor(client, "test.model-v1").extract(OTHER_WORDING)["fields"]
    assert {key: fields[key]["value"] for key in TEXT_FIELDS} == {
        "order_id": "SAMPLE-ORD-552",
        "patient_id": "SAMPLE-PT-31",
        "health_plan": "Sample Health Plus",
        "member_id": "004410",
        "ordering_provider": "Sample Provider 12",
        "facility": "Sample Radiology West",
        "exam": "CT abdomen",
    }
    assert {record["status"] for record in fields.values()} == {"supported"}
    assert fields["member_id"]["evidence"] == "subscriber no. 004410"
    assert len(client.requests) == 1


def test_fields_the_model_leaves_empty_stay_unknown_and_are_never_filled_by_offline_rules(note_001):
    """The offline rules would find the plan and the exam in this note. A model draft must not borrow them."""
    answer = flat_answer(member_id=supported("000742", "member # 000742"))
    client = FakeBedrock(tool_answer(answer))
    result = BedrockExtractor(client, "test.model-v1").extract(note_001)
    for key in ("health_plan", "exam", "facility"):
        assert result["fields"][key]["value"] is None
        assert (result["fields"][key]["status"], result["fields"][key]["reason"]) == ("unknown", "returned_empty")
    assert result["fields"]["member_id"]["value"] == "000742"
    assert result["meta"]["provider"] == "amazon-bedrock"
    assert len(client.requests) == 1


def test_two_different_plans_in_one_note_are_left_for_a_person():
    note = "Insurance on file: Sample Health Plus\nFront desk update: plan changed to Sample Health Basic\n"
    answer = flat_answer(
        health_plan={"value": "Sample Health Plus", "evidence": "Insurance on file: Sample Health Plus",
                     "other_values": ["Sample Health Basic"]},
    )
    record = BedrockExtractor(FakeBedrock(tool_answer(answer)), "m").extract(note)["fields"]["health_plan"]
    assert (record["value"], record["status"]) == (None, "conflict")
    assert record["alternatives"] == ["Sample Health Plus", "Sample Health Basic"]


def test_an_exam_read_out_of_an_order_number_selects_no_checklist(make_service, tokens):
    """The note states no exam. The letters inside the order number must not pick the office's MRI checklist."""
    note = "FICTIONAL NOTE\nImaging requested, see DEMO-MRI-031. order attached.\nmember # 000311\n"
    answer = flat_answer(
        order_id=supported("DEMO-MRI-031", "see DEMO-MRI-031"),
        exam=supported("MRI", "see DEMO-MRI-031"),
        member_id=supported("000311", "member # 000311"),
    )
    client = FakeBedrock(tool_answer(answer))
    service = make_service(BedrockExtractor(client, "test.model-v1"))
    response = service.handle({
        "operation": "create_draft", "token": tokens[A],
        "payload": {"input_kind": "note", "text": note, "attachments": ["order"], "reviewer": "Reviewer A (demo)"},
    })
    assert response["ok"], response
    draft = response["data"]
    assert draft["fields"]["order_id"]["value"] == "DEMO-MRI-031"
    assert draft["fields"]["exam"]["value"] is None
    assert draft["fields"]["exam"]["reason"] == "value_inside_longer_text"
    assert draft["policy"] is None
    assert ("no_policy", True) in [(finding["code"], finding["blocking"]) for finding in draft["findings"]]
    assert draft["can_approve"] is False
    assert len(client.requests) == 1
