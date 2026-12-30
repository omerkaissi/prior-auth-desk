"""Store contract (in-memory and DynamoDB double) and the Lambda handler."""

import json

import pytest

from conftest import TABLE
from referral_desk import lambda_handler
from referral_desk.extraction import KeywordExtractor
from referral_desk.offices import TokenRegistry, digest_token
from referral_desk.orders import OrderValidationError, validate_order
from referral_desk.service import Service
from referral_desk.store import APPROVED, PENDING, REJECTED, DynamoStore, StoreConflict, new_meta

AT = "2026-12-29T00:00:00.000000+00:00"


def audit(action, version, event_id="e1", at=AT):
    return {"event_id": event_id, "office": "office-a", "draft_id": "D-1", "version": version,
            "action": action, "reviewer": "R", "at": at, "detail": {}}


def seed(store, office="office-a", draft_id="D-1"):
    store.create_draft(office, draft_id, new_meta(office, draft_id, AT), {"version": 1, "note": "v1"},
                       audit("created", 1))


# --- Store contract: each test runs against both implementations ----------------


def test_a_draft_is_stored_under_its_office_only(store):
    seed(store)
    assert store.get_meta("office-a", "D-1")["current_version"] == 1
    assert store.get_version("office-a", "D-1", 1) == {"version": 1, "note": "v1"}
    assert store.get_meta("office-b", "D-1") is None
    assert store.get_version("office-b", "D-1", 1) is None
    assert store.list_audit("office-b", "D-1") == []


def test_the_same_draft_id_in_two_offices_stays_separate(store):
    seed(store, "office-a")
    store.create_draft("office-b", "D-1", new_meta("office-b", "D-1", AT), {"version": 1, "note": "b"},
                       {**audit("created", 1), "office": "office-b"})
    store.commit_review("office-b", "D-1", 1, APPROVED, "RB", AT, {**audit("approved", 1, "e2"), "office": "office-b"})
    assert store.get_meta("office-a", "D-1")["status"] == PENDING
    assert store.get_meta("office-b", "D-1")["status"] == APPROVED
    assert store.get_version("office-a", "D-1", 1)["note"] == "v1"


def test_creating_the_same_draft_twice_is_refused(store):
    seed(store)
    with pytest.raises(StoreConflict):
        seed(store)


def test_an_edit_needs_the_current_version_and_clears_any_approval(store):
    seed(store)
    store.commit_review("office-a", "D-1", 1, APPROVED, "R", AT, audit("approved", 1, "e2"))
    with pytest.raises(StoreConflict):
        store.commit_edit("office-a", "D-1", 7, {"version": 8}, audit("edited", 8, "e3"))
    store.commit_edit("office-a", "D-1", 1, {"version": 2, "note": "v2"}, audit("edited", 2, "e3"))
    meta = store.get_meta("office-a", "D-1")
    assert (meta["current_version"], meta["status"], meta["approved_version"], meta["reviewed_by"]) == (
        2, PENDING, None, None)
    # A second writer still holding version 1 loses.
    with pytest.raises(StoreConflict):
        store.commit_edit("office-a", "D-1", 1, {"version": 2, "note": "other"}, audit("edited", 2, "e4"))
    assert store.get_version("office-a", "D-1", 2)["note"] == "v2"
    assert store.get_version("office-a", "D-1", 1)["note"] == "v1"


def test_review_needs_the_current_pending_version(store):
    seed(store)
    with pytest.raises(StoreConflict):
        store.commit_review("office-a", "D-1", 2, APPROVED, "R", AT, audit("approved", 2, "e2"))
    with pytest.raises(StoreConflict):
        store.commit_review("office-b", "D-1", 1, APPROVED, "R", AT, audit("approved", 1, "e2"))
    store.commit_review("office-a", "D-1", 1, REJECTED, "R", AT, audit("rejected", 1, "e2"))
    with pytest.raises(StoreConflict):
        store.commit_review("office-a", "D-1", 1, APPROVED, "R", AT, audit("approved", 1, "e3"))
    assert store.get_meta("office-a", "D-1")["approved_version"] is None


def test_export_needs_the_current_approved_version(store):
    seed(store)
    with pytest.raises(StoreConflict):
        store.commit_export("office-a", "D-1", 1, audit("exported", 1, "e2"))
    store.commit_review("office-a", "D-1", 1, APPROVED, "R", AT, audit("approved", 1, "e2"))
    with pytest.raises(StoreConflict):
        store.commit_export("office-b", "D-1", 1, audit("exported", 1, "e3"))
    store.commit_export("office-a", "D-1", 1, audit("exported", 1, "e3"))
    store.commit_export("office-a", "D-1", 1, audit("exported", 1, "e4", "2026-12-29T00:00:01.000000+00:00"))
    assert store.get_meta("office-a", "D-1")["export_count"] == 2
    store.commit_edit("office-a", "D-1", 1, {"version": 2}, audit("edited", 2, "e5"))
    with pytest.raises(StoreConflict):
        store.commit_export("office-a", "D-1", 1, audit("exported", 1, "e6"))
    with pytest.raises(StoreConflict):
        store.commit_export("office-a", "D-1", 2, audit("exported", 2, "e6"))


def test_a_refused_commit_leaves_no_partial_write(store):
    seed(store)
    before = store.list_audit("office-a", "D-1")
    with pytest.raises(StoreConflict):
        store.commit_edit("office-a", "D-1", 5, {"version": 6}, audit("edited", 6, "e9"))
    assert store.list_audit("office-a", "D-1") == before
    assert store.get_version("office-a", "D-1", 6) is None


def test_audit_events_come_back_in_time_order(store):
    seed(store)
    store.commit_edit("office-a", "D-1", 1, {"version": 2}, audit("edited", 2, "e2", "2026-12-29T00:00:02.000000+00:00"))
    store.commit_review("office-a", "D-1", 2, APPROVED, "R", AT,
                        audit("approved", 2, "e3", "2026-12-29T00:00:03.000000+00:00"))
    assert [event["action"] for event in store.list_audit("office-a", "D-1")] == ["created", "edited", "approved"]


# --- Order validation -------------------------------------------------------------


def test_validation_keeps_text_and_leaves_absent_keys_absent():
    fields, attachments = validate_order({"member_id": "000742", "exam": "MRI", "facility": None, "attachments": ["Order ", "order"]})
    assert fields == {"member_id": "000742", "exam": "MRI"}
    assert attachments == ["order"]
    assert validate_order({"exam": "MRI"}) == ({"exam": "MRI"}, None)


@pytest.mark.parametrize(
    "raw",
    [[], "text", {"member_id": 742}, {"exam": "MRI", "diagnosis": "x"}, {"attachments": "order"},
     {"attachments": ["order", 3]}, {"health_plan": "x" * 200}],
)
def test_validation_rejects_malformed_orders(raw):
    with pytest.raises(OrderValidationError):
        validate_order(raw)


# --- Token registry ---------------------------------------------------------------


def test_the_registry_is_built_from_digests_and_rejects_bad_configuration(tokens):
    environ = {"OFFICE_TOKEN_SHA256": json.dumps({digest_token(tokens["office-a"]): "office-a"})}
    registry = TokenRegistry.from_env(environ)
    assert registry.resolve(tokens["office-a"]) == "office-a"
    assert registry.resolve(tokens["office-b"]) is None
    assert tokens["office-a"] not in environ["OFFICE_TOKEN_SHA256"]
    with pytest.raises(RuntimeError):
        TokenRegistry.from_env({})
    with pytest.raises(ValueError):
        TokenRegistry({digest_token("x" * 20): "office-z"})


# --- Lambda handler, with DynamoDB mocked and no model call -------------------------


@pytest.fixture
def deployed(dynamo_client, registry, monkeypatch):
    """The handler wired to the DynamoDB double and the offline rules."""
    service = Service(DynamoStore(dynamo_client, TABLE), KeywordExtractor(), registry)
    monkeypatch.setattr(lambda_handler, "_service", service)
    return lambda_handler.handler


def test_the_handler_resolves_the_office_from_the_token(deployed, tokens, json_001):
    event = {"operation": "create_draft", "token": tokens["office-a"],
             "payload": {"input_kind": "json", "text": json_001, "reviewer": "Reviewer A (demo)"}}
    created = deployed(event, None)
    assert created["ok"] and created["data"]["office"] == "office-a"
    draft_id = created["data"]["draft_id"]

    foreign = deployed({"operation": "get_draft", "token": tokens["office-b"], "payload": {"draft_id": draft_id}}, None)
    assert (foreign["status"], foreign["error"]["code"]) == (404, "not_found")
    override = deployed({"operation": "get_draft", "token": tokens["office-b"],
                         "payload": {"draft_id": draft_id, "office": "office-a"}}, None)
    assert override["error"]["code"] == "office_override_rejected"
    assert deployed({"operation": "get_draft", "payload": {"draft_id": draft_id}}, None)["status"] == 401
    assert deployed("not an object", None)["status"] == 400
    json.dumps(created)  # The response must be plain JSON for Lambda to return it.


def test_state_survives_a_fresh_handler_process(dynamo_client, registry, tokens, json_001, monkeypatch):
    """Two separate Service objects share nothing but the table."""
    first = Service(DynamoStore(dynamo_client, TABLE), KeywordExtractor(), registry)
    monkeypatch.setattr(lambda_handler, "_service", first)
    draft_id = lambda_handler.handler(
        {"operation": "create_draft", "token": tokens["office-b"],
         "payload": {"input_kind": "json", "text": json_001, "reviewer": "Reviewer B (demo)"}}, None
    )["data"]["draft_id"]

    second = Service(DynamoStore(dynamo_client, TABLE), KeywordExtractor(), registry)
    monkeypatch.setattr(lambda_handler, "_service", second)
    approved = lambda_handler.handler(
        {"operation": "review_draft", "token": tokens["office-b"],
         "payload": {"draft_id": draft_id, "version": 1, "action": "approve", "reviewer": "Reviewer B (demo)"}}, None
    )
    assert approved["data"]["status"] == "approved"
    assert [event["action"] for event in approved["data"]["audit"]] == ["created", "approved"]


def test_the_handler_log_line_has_no_token_note_or_field_values(deployed, tokens, note_001, capsys):
    deployed({"operation": "create_draft", "token": tokens["office-a"],
              "payload": {"input_kind": "note", "text": note_001, "attachments": ["order"], "reviewer": "Reviewer A (demo)"}}, None)
    deployed({"operation": "whoami", "token": "wrong-token-wrong-token-wrong", "payload": {}}, None)
    logged = capsys.readouterr().out
    lines = [json.loads(line) for line in logged.strip().splitlines()]
    assert [line["status"] for line in lines] == [200, 401]
    assert lines[0]["operation"] == "create_draft" and lines[0]["office"] == "office-a"
    assert lines[1]["code"] == "invalid_token"
    for secret in (tokens["office-a"], "wrong-token", "000742", "Demo Plan A", "still waiting", "Reviewer A"):
        assert secret not in logged
