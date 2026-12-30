"""Decide what a run may be called, from what was actually observed.

A command-line flag or a badge on the page says how a program was started.
It is not evidence that a model answered. A run is labelled live only when
both of these were observed:

- the server reported the deployed Lambda backend, and
- every draft made from a note carries what only a real Bedrock answer has:
  the approved model's ID and token counts above zero.

Anything else is labelled offline, or not proven. The evaluation and the
browser walkthrough both use this module, so they cannot disagree.
"""

from ops import contract

LIVE, OFFLINE, NOT_PROVEN = "live", "offline", "not_proven"


def is_bedrock_response(extraction):
    """True when a draft's extraction record shows a real answer from the approved model."""
    if not isinstance(extraction, dict):
        return False
    tokens_in, tokens_out = extraction.get("input_tokens"), extraction.get("output_tokens")
    return (
        extraction.get("provider") == "amazon-bedrock"
        and extraction.get("model_id") == contract.MODEL_ID
        and isinstance(tokens_in, int) and tokens_in > 0
        and isinstance(tokens_out, int) and tokens_out > 0
    )


def classify(mode, note_extractions):
    """Return `{"kind", "statement", "bedrock_responses", "note_drafts"}`.

    `mode` is what the server reported at /api/mode (or a backend description).
    `note_extractions` are the extraction records of the drafts made from notes.
    """
    mode = mode if isinstance(mode, dict) else {}
    extractions = list(note_extractions)
    responses = sum(1 for item in extractions if is_bedrock_response(item))
    result = {"bedrock_responses": responses, "note_drafts": len(extractions)}

    if mode.get("backend") == "lambda" and mode.get("live") is True:
        if extractions and responses == len(extractions):
            return {**result, "kind": LIVE, "statement": (
                f"Live: deployed AWS Lambda in {mode.get('region')} with DynamoDB state. "
                f"{responses} of {len(extractions)} note drafts carry token usage reported by "
                f"Amazon Bedrock for {contract.MODEL_ID}."
            )}
        return {**result, "kind": NOT_PROVEN, "statement": (
            "NOT live evidence: the server was set to the Lambda backend, but only "
            f"{responses} of {len(extractions)} note drafts carry a Bedrock response."
        )}

    if mode.get("backend") == "local" and mode.get("live") is False and responses == 0:
        return {**result, "kind": OFFLINE, "statement": (
            "Offline: a local process with keyword rules and in-memory state. No model and no AWS."
        )}

    return {**result, "kind": NOT_PROVEN, "statement": (
        "NOT live evidence: the backend and the extraction records do not agree."
    )}
