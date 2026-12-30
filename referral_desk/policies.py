"""Versioned fictional office checklists.

This is an exact policy lookup by authenticated office and exam. Nothing is
retrieved by similarity and no passage is given to the model, so this is not
retrieval-augmented generation.
"""

import json
import re
from pathlib import Path

POLICY_DIR = Path(__file__).resolve().parent / "policy_data"
SAFE_NAME = re.compile(r"^[A-Za-z0-9-]{1,40}$")


def get_policy(office, exam):
    """Return the checklist for this office and exam, or None when there is none.

    Only the caller's own office file is ever opened.
    """
    if not isinstance(exam, str) or not SAFE_NAME.match(office) or not SAFE_NAME.match(exam):
        return None
    path = POLICY_DIR / f"{office}.{exam}.json"
    if not path.is_file():
        return None
    with open(path, encoding="utf-8") as handle:
        policy = json.load(handle)
    if policy.get("office") != office or policy.get("exam") != exam:
        return None
    return policy


def find_section(policy, rule):
    for section in policy["sections"]:
        if section["rule"] == rule:
            return section
    return None


def cite(policy, section):
    """Build the citation shown beside a finding."""
    return {
        "policy_id": policy["policy_id"],
        "section": section["section"],
        "text": section["text"],
    }
