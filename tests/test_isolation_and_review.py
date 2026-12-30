"""Office isolation, versioned human review, stale approvals and export."""

import json

import pytest

from conftest import codes


# --- Identity -----------------------------------------------------------------


@pytest.mark.parametrize("token", [None, "", "short", "x" * 40, 12345, ["list"]])
def test_missing_or_invalid_tokens_are_rejected_before_any_work(service, token, json_001):
    for operation in ("whoami", "create_draft", "get_draft", "edit_draft", "review_draft", "export_draft"):
        response = service.handle(
            {"operation": operation, "token": token,
             "payload": {"input_kind": "json", "text": json_001, "reviewer": "R"}}
        )
        assert (response["status"], response["error"]["code"]) == (401, "invalid_token")


@pytest.mark.parametrize("key", ["office", "office_id", "tenant"])
def test_naming_an_office_in_the_request_is_rejected(office_a, json_001, key):
    payload = {"input_kind": "json", "text": json_001, "reviewer": "R", key: "office-b"}
    assert office_a.denied("create_draft", **payload) == (403, "office_override_rejected")
    top_level = office_a.service.handle(
        {"operation": "whoami", "token": office_a.token, "payload": {}, key: "office-b"}
    )
    assert top_level["error"]["code"] == "office_override_rejected"


def test_the_office_always_comes_from_the_token(office_a, office_b):
    assert office_a.ok("whoami")["office"] == "office-a"
    assert office_b.ok("whoami")["office"] == "office-b"


def test_unknown_operations_are_refused(office_a):
    assert office_a.denied("delete_everything") == (400, "unknown_operation")
    assert office_a.denied("_view") == (400, "unknown_operation")


# --- Cross-office access ------------------------------------------------------


def test_another_office_cannot_read_edit_review_or_export_a_draft(office_a, office_b, json_002):
    draft = office_b.create_json(json_002)
    draft_id = draft["draft_id"]
    office_b.ok("review_draft", draft_id=draft_id, version=1, action="approve", reviewer="Reviewer B (demo)")

    attempts = [
        office_a.raw("get_draft", draft_id=draft_id),
        office_a.raw("get_draft", draft_id=draft_id, version=1),
        office_a.raw("edit_draft", draft_id=draft_id, base_version=1, fields={"facility": "X"}, reviewer="R"),
        office_a.raw("review_draft", draft_id=draft_id, version=1, action="reject", reviewer="R"),
        office_a.raw("export_draft", draft_id=draft_id, version=1, reviewer="R"),
    ]
    for response in attempts:
        assert (response["status"], response["error"]["code"]) == (404, "not_found")
        text = json.dumps(response)
        # Nothing from Office B leaves the backend: no fields, no policy text, no citation.
        for marker in ("000851", "DEMO-MRI-002", "B-MRI", "Office B", "Demo Plan B"):
            assert marker not in text

    # A foreign ID looks exactly like an ID that does not exist.
    assert attempts[0] == office_a.raw("get_draft", draft_id="D-0000000000000000")
    # Office B's draft is untouched and still exportable by Office B.
    assert office_b.ok("export_draft", draft_id=draft_id, version=1, reviewer="Reviewer B (demo)")["export"]


def test_each_office_sees_only_its_own_checklist_for_the_same_order(office_a, office_b, json_001):
    for caller, own, foreign in ((office_a, "A-MRI-v1", "B-MRI"), (office_b, "B-MRI-v1", "A-MRI")):
        text = json.dumps(caller.create_json(json_001))
        assert own in text
        assert foreign not in text


# --- Versioned human review ---------------------------------------------------


def test_review_edit_reapprove_and_export_the_current_version(office_a, json_001):
    draft = office_a.create_json(json_001)
    draft_id = draft["draft_id"]

    # Version 1 lacks the report, so it cannot be approved or exported.
    assert office_a.denied("review_draft", draft_id=draft_id, version=1, action="approve",
                           reviewer="Reviewer A (demo)") == (422, "blocking_findings")
    assert office_a.denied("export_draft", draft_id=draft_id, version=1,
                           reviewer="Reviewer A (demo)") == (409, "not_approved")

    # A person records that the report arrived. That is a new version, rechecked.
    version_2 = office_a.ok("edit_draft", draft_id=draft_id, base_version=1,
                            attachments=["order", "report"], reviewer="Reviewer A (demo)")
    assert (version_2["version"], version_2["status"]) == (2, "pending_review")
    assert codes(version_2, blocking=True) == []
    assert version_2["follow_up"] is None

    approved = office_a.ok("review_draft", draft_id=draft_id, version=2, action="approve",
                           reviewer="Reviewer A (demo)")
    assert (approved["status"], approved["approved_version"], approved["can_export"]) == ("approved", 2, True)

    # Editing the approved draft invalidates the approval.
    version_3 = office_a.ok("edit_draft", draft_id=draft_id, base_version=2,
                            fields={"facility": "Demo Imaging Center 02"}, reviewer="Reviewer A (demo)")
    assert (version_3["version"], version_3["status"], version_3["approved_version"]) == (3, "pending_review", None)
    assert version_3["can_export"] is False
    assert office_a.denied("export_draft", draft_id=draft_id, version=3, reviewer="R") == (409, "not_approved")
    # The old approved version cannot be exported either.
    assert office_a.denied("export_draft", draft_id=draft_id, version=2, reviewer="R") == (409, "stale_version")
    # Nor can anyone approve or edit against the stale version.
    assert office_a.denied("review_draft", draft_id=draft_id, version=2, action="approve",
                           reviewer="R") == (409, "stale_version")
    assert office_a.denied("edit_draft", draft_id=draft_id, base_version=2, fields={"exam": "MRI"},
                           reviewer="R") == (409, "stale_version")

    office_a.ok("review_draft", draft_id=draft_id, version=3, action="approve", reviewer="Reviewer A (demo)")
    result = office_a.ok("export_draft", draft_id=draft_id, version=3, reviewer="Reviewer A (demo)")
    export = result["export"]
    assert export["fields"] == {
        "health_plan": "Demo Plan A",
        "member_id": "000742",
        "ordering_provider": "Demo Clinician 01",
        "facility": "Demo Imaging Center 02",
        "exam": "MRI",
    }
    assert export["fields"] == result["draft"]["mapped_fields"]
    assert export["local_metadata"] == {
        "order_id": "DEMO-MRI-001", "patient_id": "DEMO-PATIENT-01", "attachments": ["order", "report"],
    }
    assert export["review"]["version"] == 3
    assert export["review"]["office"] == "office-a"
    assert export["review"]["reviewed_by_self_reported"] == "Reviewer A (demo)"
    assert export["review"]["policy_id"] == "A-MRI-v1"

    # Earlier versions stay readable as history.
    history = office_a.ok("get_draft", draft_id=draft_id, version=1)
    assert (history["status"], history["is_current"], history["can_export"]) == ("superseded", False, False)
    assert history["attachments"] == ["order"]


def test_the_audit_trail_records_office_reviewer_action_version_and_time(office_a, json_001):
    draft_id = office_a.create_json(json_001)["draft_id"]
    office_a.ok("edit_draft", draft_id=draft_id, base_version=1, attachments=["order", "report"],
                reviewer="Second Reviewer (demo)")
    office_a.ok("review_draft", draft_id=draft_id, version=2, action="approve", reviewer="Reviewer A (demo)")
    office_a.ok("export_draft", draft_id=draft_id, version=2, reviewer="Reviewer A (demo)")
    audit = office_a.ok("get_draft", draft_id=draft_id)["audit"]
    assert [(event["action"], event["version"], event["reviewer"]) for event in audit] == [
        ("created", 1, "Reviewer A (demo)"),
        ("edited", 2, "Second Reviewer (demo)"),
        ("approved", 2, "Reviewer A (demo)"),
        ("exported", 2, "Reviewer A (demo)"),
    ]
    assert all(event["office"] == "office-a" and event["at"] for event in audit)
    assert audit[1]["detail"] == {"changed": ["attachments"]}


def test_a_rejected_draft_cannot_be_exported_or_approved_until_it_is_edited(office_b, json_001):
    draft_id = office_b.create_json(json_001)["draft_id"]
    rejected = office_b.ok("review_draft", draft_id=draft_id, version=1, action="reject", reviewer="Reviewer B (demo)")
    assert (rejected["status"], rejected["can_export"], rejected["can_approve"]) == ("rejected", False, False)
    assert office_b.denied("export_draft", draft_id=draft_id, version=1, reviewer="R") == (409, "not_approved")
    assert office_b.denied("review_draft", draft_id=draft_id, version=1, action="approve",
                           reviewer="R") == (409, "not_pending")
    edited = office_b.ok("edit_draft", draft_id=draft_id, base_version=1, fields={"facility": None},
                         reviewer="Reviewer B (demo)")
    assert (edited["version"], edited["status"]) == (2, "pending_review")
    assert "facility" not in edited["mapped_fields"]


def test_an_approval_cannot_be_granted_twice_or_without_a_reviewer(office_b, json_001):
    draft_id = office_b.create_json(json_001)["draft_id"]
    assert office_b.denied("review_draft", draft_id=draft_id, version=1, action="approve") == (400, "reviewer_required")
    assert office_b.denied("review_draft", draft_id=draft_id, version=1, action="approve",
                           reviewer="   ") == (400, "reviewer_required")
    office_b.ok("review_draft", draft_id=draft_id, version=1, action="approve", reviewer="Reviewer B (demo)")
    assert office_b.denied("review_draft", draft_id=draft_id, version=1, action="approve",
                           reviewer="Reviewer B (demo)") == (409, "not_pending")


def test_edits_are_validated_and_an_unchanged_edit_is_refused(office_b, json_001):
    draft_id = office_b.create_json(json_001)["draft_id"]
    assert office_b.denied("edit_draft", draft_id=draft_id, base_version=1, fields={"member_id": 742},
                           reviewer="R") == (422, "invalid_edit")
    assert office_b.denied("edit_draft", draft_id=draft_id, base_version=1, fields={"diagnosis": "x"},
                           reviewer="R") == (400, "bad_request")
    assert office_b.denied("edit_draft", draft_id=draft_id, base_version=1, fields={"member_id": "000742"},
                           reviewer="R") == (400, "no_changes")
    assert office_b.ok("get_draft", draft_id=draft_id)["current_version"] == 1


def test_export_has_no_facility_key_when_the_facility_is_unknown(office_b, json_002):
    draft_id = office_b.create_json(json_002)["draft_id"]
    office_b.ok("review_draft", draft_id=draft_id, version=1, action="approve", reviewer="Reviewer B (demo)")
    export = office_b.ok("export_draft", draft_id=draft_id, version=1, reviewer="Reviewer B (demo)")["export"]
    assert "facility" not in export["fields"]
    assert export["fields"]["member_id"] == "000851"
    assert export["fields"]["ordering_provider"] == "Demo Clinician 02"
