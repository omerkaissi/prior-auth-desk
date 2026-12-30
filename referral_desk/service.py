"""The fixed set of business operations.

`Service.handle` is the single entry point for the local adapter and for the
Lambda handler, so both run exactly the same rules. Its order never changes:

1. Check the request shape.
2. Resolve the office from the token. No token, no work.
3. Refuse any attempt to name an office in the payload.
4. Run the operation, scoped to the resolved office.

The model is only ever asked to extract fields. Approval and export are
separate operations that only a person can trigger.
"""

import json
import secrets
from datetime import datetime, timezone

from referral_desk.checks import run_checks
from referral_desk.extraction import MAX_NOTE_CHARS, ExtractionError
from referral_desk.offices import OFFICES
from referral_desk.orders import (
    EXPORT_FIELDS,
    METADATA_FIELDS,
    TEXT_FIELDS,
    OrderValidationError,
    validate_attachments,
    validate_order,
    validate_text_value,
)
from referral_desk.store import APPROVED, PENDING, REJECTED, StoreConflict, new_meta

OPERATIONS = ("whoami", "create_draft", "get_draft", "edit_draft", "review_draft", "export_draft")
IDENTITY_KEYS = frozenset({"office", "office_id", "office_name", "tenant", "tenant_id"})
MAX_REVIEWER_LENGTH = 60

FORM_LOCATIONS = {
    "health_plan": "§1 · plan name",
    "member_id": "§1 · member identifier",
    "ordering_provider": "§2 · ordering physician’s name",
    "facility": "§3 · facility name",
    "exam": "§4 · exam selection",
}
FORM_REFERENCE = {
    "form_id": "GR-69749 (12-25)",
    "scope": "Partial administrative mapping of page 1, sections 1–4. No insurer has validated this format.",
}


class ServiceError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _new_draft_id():
    return "D-" + secrets.token_hex(8)


class Service:
    def __init__(self, store, extractor, registry, clock=_utc_now, id_factory=_new_draft_id):
        self._store = store
        self._extractor = extractor
        self._registry = registry
        self._clock = clock
        self._new_id = id_factory

    # --- entry point ---------------------------------------------------------

    def handle(self, request):
        """Run one operation. Always returns a dict; never raises for bad input."""
        try:
            return {"ok": True, "status": 200, "data": self._dispatch(request)}
        except ServiceError as error:
            return {"ok": False, "status": error.status, "error": {"code": error.code, "message": error.message}}

    def _dispatch(self, request):
        if not isinstance(request, dict):
            raise ServiceError(400, "bad_request", "The request must be a JSON object.")
        operation = request.get("operation")
        if operation not in OPERATIONS:
            raise ServiceError(400, "unknown_operation", "That operation is not available.")
        payload = request.get("payload", {})
        if not isinstance(payload, dict):
            raise ServiceError(400, "bad_request", "The payload must be a JSON object.")

        office = self._registry.resolve(request.get("token"))
        if office is None:
            raise ServiceError(401, "invalid_token", "A valid office token is required.")
        if IDENTITY_KEYS & set(request) or IDENTITY_KEYS & set(payload):
            raise ServiceError(403, "office_override_rejected", "The office comes from the token and cannot be set.")

        return getattr(self, "_op_" + operation)(office, payload)

    # --- operations ----------------------------------------------------------

    def _op_whoami(self, office, payload):
        return dict(OFFICES[office])

    def _op_create_draft(self, office, payload):
        kind = payload.get("input_kind")
        text = payload.get("text")
        if kind not in ("json", "note"):
            raise ServiceError(400, "bad_request", "input_kind must be “json” or “note”.")
        if not isinstance(text, str) or text.strip() == "":
            raise ServiceError(400, "bad_request", "The order text is empty.")
        if len(text) > MAX_NOTE_CHARS:
            raise ServiceError(413, "input_too_large", f"The input is longer than {MAX_NOTE_CHARS} characters.")
        reviewer = self._reviewer(payload)
        inventory = self._inventory(payload.get("attachments"))

        warnings = []
        if kind == "json":
            fields, order_attachments = self._fields_from_json(text)
            report_statement = None
            extraction = {"provider": "none", "model_id": None, "latency_ms": None}
            if inventory is None:
                inventory = order_attachments or []
            elif order_attachments is not None and sorted(order_attachments) != sorted(inventory):
                warnings.append(
                    {
                        "code": "inventory_differs_from_order",
                        "blocking": False,
                        "message": "The order file lists different attachments from the inventory entered here. "
                        "The entered inventory is used.",
                        "citation": None,
                        "target": "attachments",
                    }
                )
        else:
            if inventory is None:
                raise ServiceError(400, "bad_request", "A note needs an explicit attachment inventory.")
            try:
                extracted = self._extractor.extract(text)
            except ExtractionError as error:
                # No fallback and no draft. The reviewer sees the failure as a failure.
                raise ServiceError(502, "extraction_failed", f"{error.message} Nothing was saved.") from error
            fields = extracted["fields"]
            report_statement = extracted["report_statement"]
            extraction = extracted["meta"]

        draft_id = self._new_id()
        now = self._clock()
        version_doc = self._build_version(
            office=office,
            draft_id=draft_id,
            version=1,
            source={"kind": kind, "text": text},
            fields=fields,
            attachments=inventory,
            report_statement=report_statement,
            extraction=extraction,
            extra_findings=warnings,
            created_at=now,
            created_by=reviewer,
            change="intake",
        )
        audit = self._audit(office, draft_id, 1, "created", reviewer, now)
        try:
            self._store.create_draft(office, draft_id, new_meta(office, draft_id, now), version_doc, audit)
        except StoreConflict as error:
            raise ServiceError(409, "conflict", "The draft could not be created. Try again.") from error
        return self._view(office, draft_id)

    def _op_get_draft(self, office, payload):
        return self._view(office, self._draft_id(payload), payload.get("version"))

    def _op_edit_draft(self, office, payload):
        draft_id = self._draft_id(payload)
        base_version = self._version_number(payload.get("base_version"))
        reviewer = self._reviewer(payload)
        meta, current = self._load_current(office, draft_id)
        if meta["current_version"] != base_version:
            raise ServiceError(409, "stale_version", "This draft has a newer version. Reload before editing.")

        edits = payload.get("fields", {})
        if not isinstance(edits, dict) or set(edits) - set(TEXT_FIELDS):
            raise ServiceError(400, "bad_request", "fields may only contain the known order fields.")
        problems = []
        fields = {key: dict(record) for key, record in current["fields"].items()}
        changed = []
        for key, raw_value in edits.items():
            value = validate_text_value(key, raw_value, problems)
            if value != fields[key]["value"] or (value is not None and fields[key]["status"] == "conflict"):
                fields[key] = {
                    "value": value,
                    "status": "human" if value is not None else "unknown",
                    "origin": "human_edit",
                    "evidence": None,
                    "alternatives": [],
                }
                changed.append(key)
        attachments = current["attachments"]
        if "attachments" in payload:
            new_inventory = validate_attachments(payload["attachments"], problems)
            if sorted(new_inventory) != sorted(attachments):
                attachments = new_inventory
                changed.append("attachments")
        if problems:
            raise ServiceError(422, "invalid_edit", "; ".join(problems))
        if not changed:
            raise ServiceError(400, "no_changes", "Nothing was changed.")

        now = self._clock()
        version_doc = self._build_version(
            office=office,
            draft_id=draft_id,
            version=base_version + 1,
            source=current["source"],
            fields=fields,
            attachments=attachments,
            report_statement=current["report_statement"],
            extraction=current["extraction"],
            extra_findings=[],
            created_at=now,
            created_by=reviewer,
            change="edit",
        )
        audit = self._audit(office, draft_id, base_version + 1, "edited", reviewer, now, {"changed": sorted(changed)})
        try:
            self._store.commit_edit(office, draft_id, base_version, version_doc, audit)
        except StoreConflict as error:
            raise ServiceError(409, "stale_version", "This draft changed while you were editing. Reload.") from error
        return self._view(office, draft_id)

    def _op_review_draft(self, office, payload):
        draft_id = self._draft_id(payload)
        version = self._version_number(payload.get("version"))
        action = payload.get("action")
        if action not in ("approve", "reject"):
            raise ServiceError(400, "bad_request", "action must be “approve” or “reject”.")
        reviewer = self._reviewer(payload)
        meta, current = self._load_current(office, draft_id)
        if meta["current_version"] != version:
            raise ServiceError(409, "stale_version", "A newer version exists. Review the current version.")
        if meta["status"] != PENDING:
            raise ServiceError(409, "not_pending", f"This version is already {meta['status']}.")
        if action == "approve" and any(finding["blocking"] for finding in current["findings"]):
            raise ServiceError(422, "blocking_findings", "Resolve the open findings before approving.")

        now = self._clock()
        status = APPROVED if action == "approve" else REJECTED
        audit = self._audit(office, draft_id, version, status, reviewer, now)
        try:
            self._store.commit_review(office, draft_id, version, status, reviewer, now, audit)
        except StoreConflict as error:
            raise ServiceError(409, "stale_version", "This draft changed during review. Reload.") from error
        return self._view(office, draft_id)

    def _op_export_draft(self, office, payload):
        draft_id = self._draft_id(payload)
        version = self._version_number(payload.get("version"))
        reviewer = self._reviewer(payload)
        meta, current = self._load_current(office, draft_id)
        if meta["current_version"] != version:
            raise ServiceError(409, "stale_version", "A newer version exists. Only the current version can be exported.")
        if meta["status"] != APPROVED or meta["approved_version"] != version:
            raise ServiceError(409, "not_approved", "Only the current human-approved version can be exported.")
        if any(finding["blocking"] for finding in current["findings"]):
            raise ServiceError(422, "blocking_findings", "This version has open findings and cannot be exported.")

        now = self._clock()
        audit = self._audit(office, draft_id, version, "exported", reviewer, now)
        try:
            self._store.commit_export(office, draft_id, version, audit)
        except StoreConflict as error:
            raise ServiceError(409, "not_approved", "The approval is no longer current. Reload.") from error
        return {"export": self._export_document(meta, current, now), "draft": self._view(office, draft_id)}

    # --- helpers -------------------------------------------------------------

    @staticmethod
    def _draft_id(payload):
        draft_id = payload.get("draft_id")
        if not isinstance(draft_id, str) or not 3 <= len(draft_id) <= 40:
            raise ServiceError(400, "bad_request", "draft_id is required.")
        return draft_id

    @staticmethod
    def _version_number(value):
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ServiceError(400, "bad_request", "A version number is required.")
        return value

    @staticmethod
    def _reviewer(payload):
        reviewer = payload.get("reviewer")
        if not isinstance(reviewer, str) or not reviewer.strip():
            raise ServiceError(400, "reviewer_required", "Enter a reviewer label first.")
        reviewer = reviewer.strip()
        if len(reviewer) > MAX_REVIEWER_LENGTH or not reviewer.isprintable():
            raise ServiceError(400, "reviewer_required", "The reviewer label is too long or not plain text.")
        return reviewer

    @staticmethod
    def _inventory(value):
        if value is None:
            return None
        problems = []
        inventory = validate_attachments(value, problems)
        if problems:
            raise ServiceError(422, "invalid_input", "; ".join(problems))
        return inventory

    @staticmethod
    def _fields_from_json(text):
        try:
            raw = json.loads(text)
        except json.JSONDecodeError as error:
            raise ServiceError(422, "malformed_json", f"The order is not valid JSON (line {error.lineno}).") from error
        try:
            supplied, attachments = validate_order(raw)
        except OrderValidationError as error:
            raise ServiceError(422, "invalid_order", "; ".join(error.problems)) from error
        fields = {}
        for key in TEXT_FIELDS:
            value = supplied.get(key)
            fields[key] = {
                "value": value,
                "status": "supported" if value is not None else "unknown",
                "origin": "order_json",
                "evidence": None,
                "alternatives": [],
            }
        return fields, attachments

    def _build_version(
        self, office, draft_id, version, source, fields, attachments, report_statement,
        extraction, extra_findings, created_at, created_by, change,
    ):
        policy, findings, follow_up = run_checks(office, fields, attachments, report_statement)
        return {
            "office": office,
            "draft_id": draft_id,
            "version": version,
            "source": source,
            "fields": fields,
            "attachments": attachments,
            "report_statement": report_statement,
            "extraction": extraction,
            "policy": policy,
            "findings": list(extra_findings) + findings,
            "follow_up": follow_up,
            "created_at": created_at,
            "created_by": created_by,
            "change": change,
        }

    def _audit(self, office, draft_id, version, action, reviewer, at, detail=None):
        return {
            "event_id": secrets.token_hex(4),
            "office": office,
            "draft_id": draft_id,
            "version": version,
            "action": action,
            "reviewer": reviewer,
            "at": at,
            "detail": detail or {},
        }

    def _load_current(self, office, draft_id):
        meta = self._store.get_meta(office, draft_id)
        if meta is None:
            # Same answer for "does not exist" and "belongs to another office".
            raise ServiceError(404, "not_found", "No such draft for this office.")
        current = self._store.get_version(office, draft_id, meta["current_version"])
        if current is None:
            raise ServiceError(500, "state_error", "The draft's current version is missing.")
        return meta, current

    def _view(self, office, draft_id, version=None):
        meta = self._store.get_meta(office, draft_id)
        if meta is None:
            raise ServiceError(404, "not_found", "No such draft for this office.")
        if version is None:
            version = meta["current_version"]
        version = self._version_number(version)
        document = self._store.get_version(office, draft_id, version)
        if document is None:
            raise ServiceError(404, "not_found", "No such version for this draft.")
        is_current = version == meta["current_version"]
        blocking = any(finding["blocking"] for finding in document["findings"])
        return {
            **document,
            "office_name": OFFICES[office]["name"],
            "current_version": meta["current_version"],
            "is_current": is_current,
            "status": meta["status"] if is_current else "superseded",
            "approved_version": meta["approved_version"],
            "reviewed_by": meta["reviewed_by"] if is_current else None,
            "reviewed_at": meta["reviewed_at"] if is_current else None,
            "export_count": meta["export_count"],
            "blocking": blocking,
            "can_approve": is_current and meta["status"] == PENDING and not blocking,
            "can_export": is_current and meta["status"] == APPROVED and meta["approved_version"] == version,
            "mapped_fields": self._mapped_fields(document),
            "form_locations": FORM_LOCATIONS,
            "audit": self._store.list_audit(office, draft_id),
        }

    @staticmethod
    def _mapped_fields(document):
        """The five form fields. An unknown value is left out, never filled."""
        return {
            key: document["fields"][key]["value"]
            for key in EXPORT_FIELDS
            if document["fields"][key]["value"] is not None
        }

    def _export_document(self, meta, document, exported_at):
        return {
            "export_format": "prior-auth-desk.mri-request.v1",
            "synthetic": True,
            "form_reference": FORM_REFERENCE,
            "fields": self._mapped_fields(document),
            "form_locations": FORM_LOCATIONS,
            "local_metadata": {
                **{
                    key: document["fields"][key]["value"]
                    for key in METADATA_FIELDS
                    if document["fields"][key]["value"] is not None
                },
                "attachments": document["attachments"],
            },
            "review": {
                "office": meta["office"],
                "draft_id": meta["draft_id"],
                "version": document["version"],
                "status": APPROVED,
                "reviewed_by_self_reported": meta["reviewed_by"],
                "reviewed_at": meta["reviewed_at"],
                "policy_id": document["policy"]["policy_id"] if document["policy"] else None,
                "exported_at": exported_at,
            },
            "disclaimer": "Approval means a staff member reviewed this draft. It is not a payer decision "
            "and nothing has been submitted.",
        }
