"""The expected-behavior table in docs/MILESTONES.md, one test per row."""

import json

from botocore.exceptions import ReadTimeoutError

from conftest import Caller, blank, codes, supported
from referral_desk.extraction import BedrockExtractor, ExtractionError, ScriptedExtractor


# --- Order 001 and note 001 ---------------------------------------------------


def test_office_a_flags_the_absent_report_and_cites_its_own_checklist(office_a, json_001):
    draft = office_a.create_json(json_001)
    assert draft["fields"]["member_id"]["value"] == "000742"
    assert draft["attachments"] == ["order"]
    missing = [finding for finding in draft["findings"] if finding["code"] == "missing_document"]
    assert len(missing) == 1
    assert missing[0]["target"] == "report"
    assert missing[0]["citation"]["policy_id"] == "A-MRI-v1"
    assert missing[0]["citation"]["section"] == "§1"
    assert "report" in draft["follow_up"]
    assert "A-MRI-v1 §1" in draft["follow_up"]
    assert draft["can_approve"] is False


def test_office_b_accepts_the_same_order_alone_and_shows_nothing_from_office_a(office_b, json_001):
    draft = office_b.create_json(json_001)
    assert draft["fields"]["member_id"]["value"] == "000742"
    assert draft["attachments"] == ["order"]
    assert "report" not in draft["attachments"]
    assert codes(draft) == []
    assert draft["follow_up"] is None
    assert draft["policy"]["policy_id"] == "B-MRI-v1"
    assert draft["can_approve"] is True
    assert "A-MRI" not in json.dumps(draft)
    assert "Office A" not in json.dumps(draft)


def test_note_001_keeps_the_identifier_and_a_mention_does_not_add_the_report(office_a, note_001):
    draft = office_a.create_note(note_001, ["order"])
    assert draft["fields"]["member_id"]["value"] == "000742"
    assert draft["fields"]["facility"]["value"] == "Demo Imaging Center 01"
    assert draft["attachments"] == ["order"]
    assert "missing_document" in codes(draft, blocking=True)
    assert draft["report_statement"]["label"] == "not_attached"
    assert "mention_without_document" not in codes(draft)
    assert not draft["can_approve"]


def test_an_explicit_attachment_claim_still_needs_a_real_document(office_a, note_002):
    draft = office_a.create_note(note_002, ["order"])
    assert draft["report_statement"]["label"] == "attached"
    assert draft["attachments"] == ["order"]
    assert "missing_document" in codes(draft, blocking=True)
    assert "mention_without_document" in codes(draft, blocking=False)
    assert not draft["can_approve"]


# --- Order 002 and note 002 ---------------------------------------------------


def test_order_002_has_the_report_and_the_facility_stays_unknown(office_a, office_b, json_002, note_002):
    for draft in (office_a.create_json(json_002), office_a.create_note(note_002, ["order", "report"])):
        assert draft["fields"]["facility"]["value"] is None
        assert "facility" not in draft["mapped_fields"]
        assert "missing_document" not in codes(draft)
        facility = [finding for finding in draft["findings"] if finding["code"] == "missing_field"]
        assert [finding["target"] for finding in facility] == ["facility"]
        assert facility[0]["citation"]["policy_id"] == "A-MRI-v1"
        assert facility[0]["citation"]["section"] == "§2"

    # Office B's checklist lets the facility stay pending, so nothing is flagged there.
    draft = office_b.create_note(note_002, ["order", "report"])
    assert draft["fields"]["facility"]["value"] is None
    assert codes(draft, blocking=True) == []


def test_a_model_that_fills_the_facility_from_the_old_site_is_overruled(make_service, tokens, note_002):
    raw = {
        "fields": {
            "order_id": supported("DEMO-MRI-002", "follow-up DEMO-MRI-002"),
            "patient_id": supported("DEMO-PATIENT-02", "pt DEMO-PATIENT-02"),
            "member_id": supported("000851", "ID 000851"),
            "health_plan": supported("Demo Plan B", "Demo Plan B, ID 000851"),
            "ordering_provider": supported("Demo Clinician 02", "Demo Clinician 02"),
            # Invented: this site name is nowhere in the note.
            "facility": supported("Old Imaging Site 09", "OLD SITE in chart was Old Imaging Site 09"),
            "exam": supported("MRI", "MRI order entered today"),
        },
        "report_statement": {"label": "attached", "evidence": "order + outside report attached"},
    }
    caller = Caller(make_service(ScriptedExtractor([raw])), tokens["office-a"], "Reviewer A (demo)")
    draft = caller.create_note(note_002, ["order", "report"])
    assert draft["fields"]["facility"]["value"] is None
    assert draft["fields"]["facility"]["status"] == "unverified"
    assert "unverified_extraction" in codes(draft)
    assert "Old Imaging Site 09" not in json.dumps(draft["fields"])


# --- Malformed data, missing policy, timeout, conflicting evidence -------------


def test_malformed_json_is_named_and_creates_nothing(office_a):
    assert office_a.denied("create_draft", input_kind="json", text="{not json", reviewer="R") == (422, "malformed_json")


def test_a_numeric_member_id_is_rejected_rather_than_losing_its_zeroes(office_a):
    text = json.dumps({"order_id": "DEMO-MRI-009", "member_id": 742, "exam": "MRI", "attachments": ["order"]})
    assert office_a.denied("create_draft", input_kind="json", text=text, reviewer="R") == (422, "invalid_order")


def test_an_exam_with_no_checklist_blocks_approval_and_export(office_a):
    text = json.dumps(
        {
            "order_id": "DEMO-CT-001", "patient_id": "DEMO-PATIENT-03", "member_id": "000903",
            "health_plan": "Demo Plan A", "ordering_provider": "Demo Clinician 01",
            "facility": "Demo Imaging Center 01", "exam": "CT", "attachments": ["order", "report"],
        }
    )
    draft = office_a.create_json(text)
    assert draft["policy"] is None
    assert codes(draft, blocking=True) == ["no_policy"]
    assert office_a.denied("review_draft", draft_id=draft["draft_id"], version=1, action="approve",
                           reviewer="R") == (422, "blocking_findings")
    assert office_a.denied("export_draft", draft_id=draft["draft_id"], version=1, reviewer="R") == (409, "not_approved")


def test_a_model_timeout_fails_the_request_and_saves_no_draft(make_service, tokens, note_001, store):
    class TimingOutClient:
        def converse(self, **request):
            raise ReadTimeoutError(endpoint_url="https://bedrock-runtime.invalid")

    extractor = BedrockExtractor(TimingOutClient(), "test-model")
    caller = Caller(make_service(extractor), tokens["office-a"], "Reviewer A (demo)")
    response = caller.raw("create_draft", input_kind="note", text=note_001, attachments=["order"], reviewer="R")
    assert response["ok"] is False
    assert (response["status"], response["error"]["code"]) == (502, "extraction_failed")
    assert "data" not in response
    assert "Nothing was saved" in response["error"]["message"]


def test_invalid_model_output_fails_the_request(make_service, tokens, note_001):
    extractor = ScriptedExtractor([{"fields": "not a mapping", "report_statement": {"label": "attached"}}])
    caller = Caller(make_service(extractor), tokens["office-a"], "Reviewer A (demo)")
    assert caller.denied("create_draft", input_kind="note", text=note_001, attachments=["order"],
                         reviewer="R") == (502, "extraction_failed")


def test_conflicting_member_ids_are_shown_and_block_approval_until_a_person_decides(office_b, note_001):
    note = note_001.replace("[copied again from card: 000742]", "[copied again from card: 000724]")
    draft = office_b.create_note(note, ["order"])
    member = draft["fields"]["member_id"]
    assert member["status"] == "conflict"
    assert member["value"] is None
    assert member["alternatives"] == ["000742", "000724"]
    assert codes(draft, blocking=True) == ["conflicting_values"]
    assert "member_id" not in draft["mapped_fields"]
    assert office_b.denied("review_draft", draft_id=draft["draft_id"], version=1, action="approve",
                           reviewer="R") == (422, "blocking_findings")

    fixed = office_b.ok("edit_draft", draft_id=draft["draft_id"], base_version=1,
                        fields={"member_id": "000742"}, reviewer="Reviewer B (demo)")
    assert fixed["version"] == 2
    assert fixed["fields"]["member_id"] == {
        "value": "000742", "status": "human", "origin": "human_edit", "evidence": None, "alternatives": [],
    }
    assert codes(fixed, blocking=True) == []


def test_extraction_failure_is_never_replaced_with_sample_data(make_service, tokens, note_001):
    extractor = ScriptedExtractor([ExtractionError("model_unavailable", "Bedrock rejected the request (Throttled).")])
    caller = Caller(make_service(extractor), tokens["office-a"], "Reviewer A (demo)")
    response = caller.raw("create_draft", input_kind="note", text=note_001, attachments=["order"], reviewer="R")
    assert response["ok"] is False
    assert "000742" not in json.dumps(response)


def test_blank_extraction_leaves_every_field_unknown(make_service, tokens):
    raw = {"fields": {}, "report_statement": {"label": "not_stated", "evidence": None}}
    caller = Caller(make_service(ScriptedExtractor([raw])), tokens["office-a"], "Reviewer A (demo)")
    draft = caller.create_note("A fictional note with nothing useful in it.", ["order"])
    assert all(record["value"] is None for record in draft["fields"].values())
    assert draft["mapped_fields"] == {}
    assert codes(draft, blocking=True) == ["no_policy"]
    assert blank()["value"] is None
