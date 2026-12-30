"""Deterministic checks: office checklist, attachment inventory, follow-up draft.

No model is involved here. The attachment inventory is the only evidence that
a document was received. A sentence in a note can never add one.
"""

from referral_desk.policies import cite, find_section, get_policy

FIELD_LABELS = {
    "order_id": "order ID",
    "patient_id": "internal patient ID",
    "health_plan": "health plan",
    "member_id": "member ID",
    "ordering_provider": "ordering provider",
    "facility": "current imaging facility",
    "exam": "exam",
}


def _finding(code, blocking, message, citation=None, target=None):
    return {"code": code, "blocking": blocking, "message": message, "citation": citation, "target": target}


def run_checks(office, fields, attachments, report_statement):
    """Return `(policy_summary, findings, follow_up)` for one draft version.

    `fields` maps each key to its record. `attachments` is the inventory of
    documents actually received. `report_statement` is what the note said about
    a report, or None for JSON input.
    """
    findings = []

    for key, record in fields.items():
        if record["status"] == "conflict":
            shown = ", ".join(record.get("alternatives") or [])
            findings.append(
                _finding(
                    "conflicting_values",
                    True,
                    f"The source gives more than one {FIELD_LABELS[key]} ({shown}). A reviewer must enter the correct one.",
                    target=key,
                )
            )
        elif record["status"] == "unverified":
            findings.append(
                _finding(
                    "unverified_extraction",
                    False,
                    f"A proposed {FIELD_LABELS[key]} could not be matched to the source text and was discarded.",
                    target=key,
                )
            )

    exam = fields["exam"]["value"]
    policy = get_policy(office, exam) if exam else None
    policy_summary = None
    missing_documents = []
    missing_fields = []

    if policy is None:
        reason = (
            f"This office has no checklist for the exam “{exam}”."
            if exam
            else "No exam is recorded, so no office checklist can be selected."
        )
        findings.append(_finding("no_policy", True, reason + " The draft cannot be approved or exported.", target="exam"))
    else:
        policy_summary = {
            "policy_id": policy["policy_id"],
            "title": policy["title"],
            "version": policy["version"],
            "sections": [cite(policy, section) for section in policy["sections"]],
        }
        documents = find_section(policy, "required_documents")
        for document in documents["documents"]:
            if document not in attachments:
                missing_documents.append((document, documents))
                findings.append(
                    _finding(
                        "missing_document",
                        True,
                        f"The {document} is required and is not in the attachment inventory.",
                        citation=cite(policy, documents),
                        target=document,
                    )
                )
        required = find_section(policy, "required_fields")
        for key in required["fields"]:
            record = fields[key]
            if record["value"] is None and record["status"] != "conflict":
                missing_fields.append((key, required))
                findings.append(
                    _finding(
                        "missing_field",
                        True,
                        f"The {FIELD_LABELS[key]} is required and is unknown.",
                        citation=cite(policy, required),
                        target=key,
                    )
                )

    if report_statement is not None:
        if report_statement["label"] == "attached" and "report" not in attachments:
            findings.append(
                _finding(
                    "mention_without_document",
                    False,
                    "The note reads as if a report is attached, but no report is in the inventory. "
                    "A mention does not add a document.",
                    target="report",
                )
            )
        if report_statement["label"] == "not_attached" and "report" in attachments:
            findings.append(
                _finding(
                    "inventory_differs_from_note",
                    False,
                    "The inventory lists a report, but the note says it has not arrived. Check the packet.",
                    target="report",
                )
            )

    follow_up = _draft_follow_up(fields, policy, missing_documents, missing_fields)
    return policy_summary, findings, follow_up


def _draft_follow_up(fields, policy, missing_documents, missing_fields):
    """A fixed-template request for what the office checklist still needs."""
    if policy is None or not (missing_documents or missing_fields):
        return None
    order_id = fields["order_id"]["value"] or "(order ID unknown)"
    lines = [
        f"Subject: Information needed for MRI request {order_id}",
        "",
        "Hello,",
        "",
        f"We are preparing the MRI request for order {order_id}. "
        "Our office checklist asks for the following before we can finish it:",
        "",
    ]
    for document, section in missing_documents:
        lines.append(
            f"- A copy of the {document} ({policy['policy_id']} {section['section']}). "
            "We have not received it in the packet."
        )
    for key, section in missing_fields:
        lines.append(f"- The {FIELD_LABELS[key]} ({policy['policy_id']} {section['section']}).")
    lines += [
        "",
        "Please send these to our office. Thank you.",
        "",
        "[Draft for staff review. Nothing has been sent. Staff choose the recipient.]",
    ]
    return "\n".join(lines)
