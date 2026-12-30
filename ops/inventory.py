"""The private record of one deployment.

Written before the stack is requested and updated at each step, so a crash or
a failed deployment still leaves an exact account of what was asked for. The
teardown deletes only what this record proves the run created.

The file holds the account number and full ARNs. It lives in `.secrets/`,
which Git ignores, with owner-only permissions. Sanitized summaries for the
evidence folder are produced separately and contain neither.
"""

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from ops import contract

ROOT = Path(__file__).resolve().parents[1]
PATH = ROOT / ".secrets" / "aws-deployment.json"

# Statuses, in the order a healthy run moves through them.
CREATING = "creating"
CREATE_UNCONFIRMED = "create_unconfirmed"
CREATE_FAILED = "create_failed"
DEPLOYED_UNVERIFIED = "deployed_unverified"
DEPLOYED = "deployed"
DELETING = "deleting"
DELETE_FAILED = "delete_failed"
DELETED = "deleted"


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load(path=PATH):
    path = Path(path)
    if not path.is_file():
        return None
    record = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(record, dict) or record.get("schema") != 1 or not record.get("run_id"):
        raise ValueError(f"{path.name} is not a deployment record this version understands.")
    return record


def save(record, path=PATH):
    path = Path(path)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(record, handle, indent=2)
        handle.write("\n")
    os.replace(temporary, path)


def archive(path=PATH):
    """Keep a closed run's record under its run ID before a new run starts."""
    path = Path(path)
    record = load(path)
    if record is not None:
        os.replace(path, path.with_name(f"aws-deployment-{record['run_id']}.json"))


def new(run_id, identity, now=utc_now):
    return {
        "schema": 1,
        "run_id": run_id,
        "status": CREATING,
        "account_id": identity.account,
        "principal_arn": identity.arn,
        "region": contract.REGION,
        "stack_name": contract.STACK_NAME,
        "stack_id": None,
        "started_at": now(),
        "resources": {},
        "code_sha256": None,
        "delete_attempts": 0,
        "verified_deleted_at": None,
        "log": [],
    }


def note(record, event, now=utc_now):
    record["log"].append({"at": now(), "event": contract.mask(event)})
