"""The one way any local program reaches the deployed function.

The page's server and the evaluation both call `build_live_backend`, so they
share the same restrictions:

- The developer's own session is used for exactly two things: confirming who
  is signed in, and assuming the invoke-only role. It never invokes the
  function, and it has no permission to.
- Every request to the function is signed with the invoke-only role's
  temporary credentials, sent once, with no retry.
- Every request that will reach the model is counted against a hard limit
  first. The count is of attempts: a request that fails or times out still
  uses one, because it may still have been billed. Each deployment has its own
  count, so a program left running from an earlier run cannot reset it. A
  count that cannot be read or trusted stops the request.
- Before every request the private deployment record is read again. If the
  deployment was deleted or replaced since this program started, nothing is
  sent.

The limit covers programs that use this module. It is kept on the laptop and
is not enforced by AWS.

The function name, the role name and the region are fixed by the contract.
The account comes from the verified session, never from an argument.
"""

import fcntl
import json
import os
from pathlib import Path

from ops import contract, inventory
from ops.aws import OpsError, failure_text, open_session, verify_identity
from referral_desk import aws_settings
from referral_desk.backends import BackendError, LambdaBackend

LEDGER_PATH = inventory.ROOT / ".secrets" / "model-call-ledger.json"


def reaches_the_model(request):
    """A note is the only input that is sent to the model."""
    payload = request.get("payload") if isinstance(request, dict) else None
    return (
        isinstance(payload, dict)
        and request.get("operation") == "create_draft"
        and payload.get("input_kind") == "note"
    )


class CallLedger:
    """A small file counting model call attempts, one count per run. Safe across processes."""

    def __init__(self, path, run_id, limit):
        self._path = Path(path)
        self.run_id = run_id
        self.limit = limit

    def _update(self, change=None):
        """Serialize writers on a stable lock. Keep each deployment's count separate."""
        self._path.parent.mkdir(mode=0o700, exist_ok=True)
        lock_path = self._path.with_suffix(self._path.suffix + ".lock")
        try:
            descriptor = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
            with os.fdopen(descriptor, "r+") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                if self._path.exists():
                    contents = json.loads(self._path.read_text(encoding="utf-8"))
                    if not isinstance(contents, dict):
                        raise ValueError
                    if "run_id" in contents:  # migrate the previous one-run file without losing the count
                        runs = {contents["run_id"]: contents}
                    else:
                        runs = contents["runs"]
                    if not isinstance(runs, dict) or not runs:
                        raise ValueError
                else:
                    runs = {}
                state = runs.get(self.run_id)
                if state is None and self.run_id in runs:
                    raise ValueError
                if state is None:
                    state = {"run_id": self.run_id, "limit": self.limit, "attempts": 0}
                if (not isinstance(state, dict) or state.get("run_id") != self.run_id
                        or state.get("limit") != self.limit or type(state.get("attempts")) is not int
                        or not 0 <= state["attempts"] <= self.limit):
                    raise ValueError
                if change is None and runs:
                    return state
                runs[self.run_id] = change(state) if change is not None else state
                # Replacement is atomic. A failed write cannot leave an empty ledger.
                inventory.save({"runs": runs}, self._path)
                return state
        except (KeyError, OSError, TypeError, ValueError) as error:
            raise BackendError("call_budget_unknown", "Cannot confirm the call count. Nothing was sent.") from error

    def claim(self):
        """Reserve one attempt, or refuse. Returns the number used so far."""

        def take(state):
            if state["attempts"] >= self.limit:
                raise BackendError(
                    "call_budget_exhausted",
                    f"This run's limit of {self.limit} model calls has been used. Nothing was sent.",
                )
            state["attempts"] += 1
            return state

        return self._update(take)["attempts"]

    def used(self):
        return self._update()["attempts"]


class BudgetedBackend:
    """Counts a model call attempt before forwarding it. Everything else passes through."""

    live = True

    def __init__(self, inner, ledger, check_run=None):
        self._check_run = check_run
        self._inner = inner
        self.ledger = ledger
        self.description = {**inner.description, "model_call_limit": ledger.limit}

    def invoke(self, request):
        if self._check_run is not None:
            self._check_run()
        if reaches_the_model(request):
            self.ledger.claim()
        return self._inner.invoke(request)


def _session_from(credentials):
    import boto3

    return boto3.Session(
        aws_access_key_id=credentials["AccessKeyId"],
        aws_secret_access_key=credentials["SecretAccessKey"],
        aws_session_token=credentials["SessionToken"],
        region_name=contract.REGION,
    )


def build_live_backend(environ=None, inventory_path=inventory.PATH, ledger_path=LEDGER_PATH,
                       open_developer_session=open_session, session_from_credentials=_session_from):
    """Verify the caller, assume the invoke-only role and return the budgeted backend."""
    from botocore.exceptions import BotoCoreError, ClientError

    session, expected_arn = open_developer_session(environ)
    sts = session.client("sts", config=aws_settings.control_config())
    identity = verify_identity(sts, expected_arn)

    record = inventory.load(inventory_path)
    if record is None or record["status"] != inventory.DEPLOYED:
        raise OpsError("No verified deployment is recorded for this checkout. Deploy first: python -m ops deploy")
    if record["account_id"] != identity.account or record["region"] != contract.REGION:
        raise OpsError("The signed-in account or region is not the one this run was deployed to.")

    try:
        credentials = sts.assume_role(
            RoleArn=contract.role_arn(identity.account, contract.INVOKER_ROLE_NAME),
            RoleSessionName="prior-auth-desk-local",
            DurationSeconds=3600,
        )["Credentials"]
    except (ClientError, BotoCoreError) as error:
        raise OpsError(f"Could not assume the invoke-only role ({failure_text(error)}).") from error

    client = session_from_credentials(credentials).client("lambda", config=aws_settings.invoke_config())
    backend = LambdaBackend(client, contract.FUNCTION_NAME, contract.REGION, contract.MODEL_ID,
                            run_id=record["run_id"])
    def check_run():
        try:
            current = inventory.load(inventory_path)
        except (OSError, ValueError) as error:
            raise BackendError("deployment_unknown", "Cannot verify the current deployment. Nothing was sent.") from error
        if (current is None or current.get("status") != inventory.DEPLOYED
                or any(current.get(k) != record.get(k) for k in ("run_id", "account_id", "region", "stack_id"))):
            raise BackendError("deployment_changed", "Deployment changed. Restart the live client. Nothing was sent.")

    return BudgetedBackend(backend, CallLedger(ledger_path, record["run_id"], contract.MODEL_CALL_LIMIT), check_run)
