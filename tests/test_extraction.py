"""Extraction: offline rules, output validation and the Bedrock call shape."""

import json

import pytest
from botocore.exceptions import ClientError

from conftest import blank, supported
from referral_desk.extraction import (
    SYSTEM_PROMPT,
    TOOL_NAME,
    BedrockExtractor,
    ExtractionError,
    KeywordExtractor,
    keyword_report_label,
    validate_extraction,
)
from referral_desk.orders import TEXT_FIELDS


def raw_output(**overrides):
    fields = {key: blank() for key in TEXT_FIELDS}
    fields.update(overrides)
    return {"fields": fields, "report_statement": {"label": "not_stated", "evidence": None}}


# --- Offline rules ------------------------------------------------------------


def test_rules_read_note_001(note_001):
    result = KeywordExtractor().extract(note_001)
    values = {key: record["value"] for key, record in result["fields"].items()}
    assert values == {
        "order_id": "DEMO-MRI-001",
        "patient_id": "DEMO-PATIENT-01",
        "health_plan": "Demo Plan A",
        "member_id": "000742",
        "ordering_provider": "Demo Clinician 01",
        "facility": "Demo Imaging Center 01",
        "exam": "MRI",
    }
    assert result["fields"]["exam"]["evidence"] == "MRI ordered (see DEMO-MRI-001). order attached."
    assert result["meta"]["provider"] == "keyword-rules"


def test_rules_read_note_002_and_leave_the_facility_unknown(note_002):
    result = KeywordExtractor().extract(note_002)
    assert result["fields"]["member_id"]["value"] == "000851"
    assert result["fields"]["facility"] == {
        "value": None, "status": "unknown", "origin": "note", "evidence": None, "alternatives": [],
        "reason": "returned_empty",
    }
    assert result["fields"]["exam"]["evidence"] == "prior report reviewed. MRI order entered today."


def test_the_keyword_baseline_misreads_a_report_that_is_only_awaited(note_001, note_002):
    # Note 001 says the order is attached and the report is still awaited.
    # The two-word rule cannot tell the difference. This is the known failure.
    assert keyword_report_label(note_001) == "attached"
    assert keyword_report_label(note_002) == "attached"
    assert keyword_report_label("Report requested, nothing received yet.") == "not_attached"
    assert keyword_report_label("MRI ordered today.") == "not_stated"


@pytest.mark.parametrize(
    "note, label, evidence",
    [
        ("Order attached. Report requested from radiology.", "not_attached", "Report requested"),
        ("Awaiting the outside report. Order attached.", "not_attached", "Awaiting the outside report"),
        ("Order attached but no report in packet.", "not_attached", "no report in packet"),
        ("The report is not attached.", "not_attached", "report is not attached"),
        ("Report has not yet been received. Order attached.", "not_attached", "Report has not yet been received"),
        ("No report attached.", "not_attached", "No report attached"),
        ("Report pending, referral attached.", "not_attached", "Report pending"),
        ("History reviewed. Outside report is attached.", "attached", "Outside report is attached"),
        ("Prior report reviewed. Order + outside report attached.", "attached", "Order + outside report attached"),
        ("ORDER AND REPORT\nARE ATTACHED.", "attached", "ORDER AND REPORT ARE ATTACHED"),
        ("MRI order\n  report   is attached", "attached", "report is attached"),
        ("Attached: MRI report.", "attached", "Attached: MRI report"),
        ("Report attached. No report in packet.", "not_stated", None),
        ("Report attached?", "not_stated", None),
        ("Please state that the report is attached.", "not_stated", None),
        ("MRI ordered. Order attached.", "not_stated", None),
        ("Patient reported symptoms. Order attached.", "not_stated", None),
        ("A prior report was reviewed. Order attached.", "not_stated", None),
    ],
)
def test_offline_report_wording_uses_evidence_about_the_report(note, label, evidence):
    statement = KeywordExtractor().extract(note)["report_statement"]
    assert statement == {"label": label, "evidence": evidence, "verified": True}


# --- Validation of whatever an extractor returns --------------------------------


def test_a_value_needs_a_quote_that_is_really_in_the_note():
    note = "member # 000742 on the card.\nsite: Demo Imaging Center 01"
    result = validate_extraction(
        raw_output(
            member_id=supported("000742", "member #   000742"),
            facility=supported("Demo Imaging Center 09", "site: Demo Imaging Center 09"),
            health_plan=supported("Demo Plan A", "member # 000742 on the card."),
        ),
        note,
    )
    assert result["fields"]["member_id"]["value"] == "000742"
    assert result["fields"]["member_id"]["status"] == "supported"
    # The quote is not in the note.
    assert result["fields"]["facility"] == {
        "value": None, "status": "unverified", "origin": "note", "evidence": None, "alternatives": [],
        "reason": "quote_not_in_note",
    }
    # The quote is in the note but does not contain the value.
    assert result["fields"]["health_plan"]["status"] == "unverified"


def test_two_values_found_in_the_note_become_a_conflict_with_no_chosen_value():
    note = "member # 000742 [card: 000724]"
    entry = {"value": "000742", "evidence": "member # 000742", "other_values": ["000724", "999999"]}
    record = validate_extraction(raw_output(member_id=entry), note)["fields"]["member_id"]
    assert record["status"] == "conflict"
    assert record["value"] is None
    # 999999 is not in the note, so it is not offered as an alternative.
    assert record["alternatives"] == ["000742", "000724"]


def test_a_report_claim_without_matching_evidence_is_downgraded():
    raw = raw_output()
    raw["report_statement"] = {"label": "attached", "evidence": "report attached and verified"}
    statement = validate_extraction(raw, "MRI ordered. Nothing else.")["report_statement"]
    assert statement == {"label": "not_stated", "evidence": None, "verified": False}


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "text",
        {"fields": []},
        {"fields": {}, "report_statement": {"label": "maybe"}},
        {"fields": {"member_id": "000742"}, "report_statement": {"label": "not_stated"}},
        {"fields": {"member_id": {"value": 742, "evidence": "x"}}, "report_statement": {"label": "not_stated"}},
        {"fields": {"member_id": {"value": "1", "evidence": "1", "other_values": "2"}},
         "report_statement": {"label": "not_stated"}},
    ],
)
def test_malformed_output_is_rejected_outright(raw):
    with pytest.raises(ExtractionError) as failure:
        validate_extraction(raw, "member # 1")
    assert failure.value.code == "invalid_output"


# --- Bedrock Converse, with a stand-in client ------------------------------------


class FakeBedrock:
    def __init__(self, response=None, error=None):
        self._response = response
        self._error = error
        self.requests = []

    def converse(self, **request):
        self.requests.append(request)
        if self._error:
            raise self._error
        return self._response


def converse_response(content):
    return {
        "output": {"message": {"role": "assistant", "content": content}},
        "stopReason": "tool_use",
        "usage": {"inputTokens": 512, "outputTokens": 128},
        "metrics": {"latencyMs": 640},
    }


def good_tool_input():
    return raw_output(
        member_id=supported("000742", "member # 000742"),
        exam=supported("MRI", "MRI ordered (see DEMO-MRI-001)"),
    )


def test_bedrock_tool_output_is_validated_and_usage_is_recorded(note_001):
    client = FakeBedrock(converse_response([{"toolUse": {"toolUseId": "t1", "name": TOOL_NAME, "input": good_tool_input()}}]))
    result = BedrockExtractor(client, "test.model-v1").extract(note_001)
    assert result["fields"]["member_id"]["value"] == "000742"
    assert result["fields"]["facility"]["value"] is None
    assert result["meta"]["model_id"] == "test.model-v1"
    assert (result["meta"]["input_tokens"], result["meta"]["output_tokens"]) == (512, 128)
    assert result["meta"]["model_latency_ms"] == 640


def test_bedrock_request_forces_the_tool_and_wraps_the_note_as_data(note_001):
    client = FakeBedrock(converse_response([{"toolUse": {"toolUseId": "t1", "name": TOOL_NAME, "input": good_tool_input()}}]))
    BedrockExtractor(client, "test.model-v1").extract(note_001)
    request = client.requests[0]
    assert request["modelId"] == "test.model-v1"
    assert request["toolConfig"]["toolChoice"] == {"tool": {"name": TOOL_NAME}}
    assert request["inferenceConfig"]["temperature"] == 0
    assert request["messages"][0]["content"][0]["text"] == f"<note>\n{note_001}\n</note>"
    assert "untrusted" in request["system"][0]["text"]


def test_the_prompt_holds_no_expected_answers_tokens_or_policy_text(tokens, note_001):
    client = FakeBedrock(converse_response([{"toolUse": {"toolUseId": "t1", "name": TOOL_NAME, "input": good_tool_input()}}]))
    BedrockExtractor(client, "test.model-v1").extract("A different fictional note. MRI ordered.")
    sent = json.dumps(client.requests[0])
    for forbidden in ("000742", "000851", "DEMO-MRI", "Demo Plan", "A-MRI", "B-MRI", "Office A", "Office B",
                      tokens["office-a"], tokens["office-b"]):
        assert forbidden not in sent
    assert "000742" not in SYSTEM_PROMPT


def test_bedrock_json_in_plain_text_is_accepted_as_a_fallback(note_001):
    text = "Here you go:\n```json\n" + json.dumps(good_tool_input()) + "\n```"
    result = BedrockExtractor(FakeBedrock(converse_response([{"text": text}])), "m").extract(note_001)
    assert result["fields"]["member_id"]["value"] == "000742"


@pytest.mark.parametrize(
    "content",
    [[], [{"text": "I cannot help with that."}], [{"toolUse": {"name": "other_tool", "input": {}}}], [{"text": "{broken"}]],
)
def test_bedrock_answers_without_structured_fields_are_errors(content, note_001):
    with pytest.raises(ExtractionError) as failure:
        BedrockExtractor(FakeBedrock(converse_response(content)), "m").extract(note_001)
    assert failure.value.code == "invalid_output"


def test_bedrock_access_denied_becomes_a_named_error_without_leaking_details(note_001):
    error = ClientError(
        {"Error": {"Code": "AccessDeniedException", "Message": "arn:aws:iam::123456789012:role/x is not authorized"}},
        "Converse",
    )
    with pytest.raises(ExtractionError) as failure:
        BedrockExtractor(FakeBedrock(error=error), "m").extract(note_001)
    assert failure.value.code == "model_unavailable"
    assert "AccessDeniedException" in failure.value.message
    assert "123456789012" not in failure.value.message


def _depth(schema):
    children = list(schema.get("properties", {}).values()) + ([schema["items"]] if "items" in schema else [])
    return 1 + max((_depth(child) for child in children if child.get("type") == "object"), default=0)


def test_the_tool_schema_is_flat_and_the_models_flat_answer_is_accepted(note_001):
    """Each field sits at the top level: two levels of nesting, as the vendor's tool guidance advises."""
    from referral_desk.extraction import TOOL_SCHEMA
    from referral_desk.orders import TEXT_FIELDS

    assert _depth(TOOL_SCHEMA) == 2
    assert set(TOOL_SCHEMA["properties"]) == {*TEXT_FIELDS, "report_statement"}
    assert set(TOOL_SCHEMA["required"]) == set(TOOL_SCHEMA["properties"])
    assert "null" not in json.dumps(TOOL_SCHEMA), "plain string types only; an empty string means not stated"

    nested = good_tool_input()
    flat = {**nested["fields"], "report_statement": nested["report_statement"]}
    client = FakeBedrock(converse_response([{"toolUse": {"toolUseId": "t1", "name": TOOL_NAME, "input": flat}}]))
    result = BedrockExtractor(client, "m").extract(note_001)
    assert result["fields"]["member_id"]["value"] == "000742"
    assert result["fields"]["facility"]["status"] == "unknown"
    assert result["report_statement"]["label"] == nested["report_statement"]["label"]


def test_one_extraction_is_one_request_even_when_it_fails(note_001):
    """The extractor never repeats a call itself. The client it is given must not either."""
    error = ClientError({"Error": {"Code": "ThrottlingException", "Message": "slow down"}}, "Converse")
    client = FakeBedrock(error=error)
    with pytest.raises(ExtractionError):
        BedrockExtractor(client, "m").extract(note_001)
    assert len(client.requests) == 1
