"""Load and validate a synthetic MRI order.

`load_order` is the file boundary: it returns exactly what the JSON file holds.
`validate_order` is the trust boundary: it rejects malformed data and keeps
identifiers as text, without adding keys that were never supplied.
"""

import json

# The five administrative fields that map to the public form (docs/FORM_MAPPING.md).
EXPORT_FIELDS = ("health_plan", "member_id", "ordering_provider", "facility", "exam")
# Local metadata with no target on the form.
METADATA_FIELDS = ("order_id", "patient_id")
TEXT_FIELDS = METADATA_FIELDS + EXPORT_FIELDS
KNOWN_KEYS = frozenset(TEXT_FIELDS) | {"attachments"}

MAX_FIELD_LENGTH = 120
MAX_ATTACHMENTS = 20
MAX_LABEL_LENGTH = 40


class OrderValidationError(ValueError):
    """The supplied order is malformed. `problems` lists every issue found."""

    def __init__(self, problems):
        super().__init__("; ".join(problems))
        self.problems = list(problems)


def load_order(path):
    """Return the order stored in the UTF-8 JSON file at `path` as a dictionary."""
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def validate_text_value(key, value, problems):
    """Return a clean string, or None for unknown. Append to `problems` when invalid."""
    if value is None:
        return None
    if not isinstance(value, str):
        # A number would silently lose leading zeroes ("000742" -> 742).
        problems.append(f"{key} must be text, got {type(value).__name__}")
        return None
    if value.strip() == "":
        return None
    if len(value) > MAX_FIELD_LENGTH:
        problems.append(f"{key} is longer than {MAX_FIELD_LENGTH} characters")
        return None
    return value


def validate_attachments(value, problems):
    """Return the inventory of received documents as a list of labels."""
    if value is None:
        return []
    if not isinstance(value, list):
        problems.append("attachments must be a list of document labels")
        return []
    if len(value) > MAX_ATTACHMENTS:
        problems.append(f"attachments has more than {MAX_ATTACHMENTS} entries")
        return []
    labels = []
    for item in value:
        if not isinstance(item, str) or item.strip() == "":
            problems.append("each attachment must be a non-empty text label")
            continue
        label = item.strip().lower()
        if len(label) > MAX_LABEL_LENGTH:
            problems.append(f"attachment label is longer than {MAX_LABEL_LENGTH} characters")
            continue
        if label not in labels:
            labels.append(label)
    return labels


def validate_order(raw):
    """Check a decoded order and return `(fields, attachments)`.

    `fields` holds only the keys that were supplied with a value, so an absent
    facility stays absent. `attachments` is None when the order did not list any.
    """
    if not isinstance(raw, dict):
        raise OrderValidationError(["the order must be a JSON object"])
    problems = []
    unknown = sorted(set(raw) - KNOWN_KEYS)
    if unknown:
        problems.append("unexpected keys: " + ", ".join(str(key)[:40] for key in unknown))
    fields = {}
    for key in TEXT_FIELDS:
        if key in raw:
            value = validate_text_value(key, raw[key], problems)
            if value is not None:
                fields[key] = value
    attachments = None
    if "attachments" in raw:
        attachments = validate_attachments(raw["attachments"], problems)
    if problems:
        raise OrderValidationError(problems)
    return fields, attachments
