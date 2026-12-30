"""Create the disposable stack once. Never updates or adopts an existing one.

Order of work:

1. All six names must be confirmed absent. Present or unknown stops the run.
2. A private inventory is written before CloudFormation is asked for anything.
3. `CreateStack` with the project tag, a unique run ID, no service role and
   no change set. A failure rolls back and is reported; nothing is retried.
4. What was built is read back and compared: names, tags, the roles'
   permissions boundary and the absence of attached managed policies.
5. The application package is uploaded to the tagged function and its
   digest is confirmed.

No model is called and the function is not invoked here.
"""

import base64
import hashlib
import secrets
import time
from datetime import datetime, timezone

from botocore.exceptions import BotoCoreError, ClientError

from ops import contract, inventory, probe
from ops.aws import OpsError, failure_text

_AWS_ERRORS = (ClientError, BotoCoreError)
CREATE_SUCCESS = "CREATE_COMPLETE"
CREATE_IN_PROGRESS = ("CREATE_IN_PROGRESS", "ROLLBACK_IN_PROGRESS", "REVIEW_IN_PROGRESS")
POLL_SECONDS = 5
CREATE_WAIT_SECONDS = 600
UPLOAD_WAIT_SECONDS = 120
MAX_CONSECUTIVE_READ_FAILURES = 3


def new_run_id(now=None):
    now = now or datetime.now(timezone.utc)
    return f"run-{now:%Y%m%d}t{now:%H%M%S}z-{secrets.token_hex(4)}"


def wait_for_stack(cloudformation, stack_id, in_progress, timeout, say, sleep=time.sleep):
    """Poll one stack by its ID until it leaves the in-progress statuses."""
    waited, failures, last = 0, 0, None
    while True:
        found = probe.probe_stack(cloudformation, stack_id)
        if found.state == probe.PRESENT:
            failures = 0
            status = found.ids["status"]
            if status != last:
                say(f"  stack status: {status}")
                last = status
            if status not in in_progress:
                return found
        else:
            failures += 1
            if failures >= MAX_CONSECUTIVE_READ_FAILURES:
                raise OpsError(
                    f"Lost sight of the stack while waiting ({found.reason or found.state}). "
                    "Its state is unknown. Run: python -m ops status"
                )
        if waited >= timeout:
            raise OpsError(f"The stack was still {last} after {timeout} seconds. Run: python -m ops status")
        sleep(POLL_SECONDS)
        waited += POLL_SECONDS


def failed_events(cloudformation, stack_id, limit=8):
    """Masked reasons for the resources that failed, newest first."""
    try:
        events = cloudformation.describe_stack_events(StackName=stack_id).get("StackEvents", [])
    except _AWS_ERRORS as error:
        return [f"(events not readable: {failure_text(error)})"]
    lines = []
    for event in events:
        if str(event.get("ResourceStatus", "")).endswith("_FAILED"):
            reason = " ".join(str(event.get("ResourceStatusReason", "")).split())
            lines.append(contract.mask(
                f"{event.get('LogicalResourceId')} · {event.get('ResourceStatus')} · {reason}"
            )[:300])
    return lines[:limit]


def read_back(clients, record, say):
    """Compare what exists with what the template promised. Fill in the inventory."""
    run_id, account = record["run_id"], record["account_id"]
    problems = []

    try:
        listed = clients.cloudformation.describe_stack_resources(StackName=record["stack_id"])["StackResources"]
    except _AWS_ERRORS as error:
        raise OpsError(f"Could not list the stack's resources ({failure_text(error)}).") from error
    actual = {item.get("LogicalResourceId"): (item.get("ResourceType"), item.get("PhysicalResourceId"))
              for item in listed}
    expected = {
        logical: (kind, contract.RESOURCE_NAMES[key]) for key, (logical, kind) in contract.STACK_RESOURCES.items()
    }
    if actual != expected:
        problems.append("the stack's resources are not exactly the five expected names")

    found = probe.probe_all(clients, record["stack_id"])
    for key, item in found.items():
        if item.state != probe.PRESENT:
            problems.append(f"{item.name}: {item.state} {item.reason}".strip())
            continue
        record["resources"][key] = {"name": item.name, **item.ids}
        if not probe.carries_run_tags(item, run_id):
            problems.append(f"{item.name}: project and run-id tags not confirmed {item.reason}".strip())

    for key in ("runtime_role", "invoker_role"):
        item = found[key]
        if item.state != probe.PRESENT:
            continue
        if item.ids.get("boundary_arn") != contract.boundary_arn(account):
            problems.append(f"{item.name}: the permissions boundary is missing or different")
        try:
            attached = clients.iam.list_attached_role_policies(RoleName=item.name).get("AttachedPolicies", [])
            inline = clients.iam.list_role_policies(RoleName=item.name).get("PolicyNames", [])
        except _AWS_ERRORS as error:
            problems.append(f"{item.name}: policies not readable ({failure_text(error)})")
            continue
        if attached:
            problems.append(f"{item.name}: has attached managed policies, expected none")
        if len(inline) != 1:
            problems.append(f"{item.name}: expected exactly one inline policy, found {len(inline)}")

    function = found["function"]
    if function.state == probe.PRESENT and function.ids.get("role_arn") != contract.role_arn(
        account, contract.RUNTIME_ROLE_NAME
    ):
        problems.append(f"{function.name}: runs as an unexpected role")

    for key in contract.RESOURCE_KEYS:
        say(f"  {found[key].state:<8} {found[key].name}")
    return problems


def upload_code(lambda_client, zip_bytes, record, say, sleep=time.sleep):
    """Replace the placeholder with the real package and confirm its digest."""
    expected = base64.b64encode(hashlib.sha256(zip_bytes).digest()).decode("ascii")
    try:
        lambda_client.update_function_code(FunctionName=contract.FUNCTION_NAME, ZipFile=zip_bytes)
    except _AWS_ERRORS as error:
        raise OpsError(f"The code upload was refused ({failure_text(error)}).") from error
    waited = 0
    while True:
        try:
            config = lambda_client.get_function_configuration(FunctionName=contract.FUNCTION_NAME)
        except _AWS_ERRORS as error:
            raise OpsError(f"Could not confirm the uploaded code ({failure_text(error)}).") from error
        status = config.get("LastUpdateStatus")
        if status == "Successful" and config.get("State") == "Active":
            if config.get("CodeSha256") != expected:
                raise OpsError("The function's code digest is not the package that was just uploaded.")
            record["code_sha256"] = expected
            say("  code uploaded and its digest confirmed")
            return
        if status == "Failed":
            raise OpsError("Lambda reported that the code update failed.")
        if waited >= UPLOAD_WAIT_SECONDS:
            raise OpsError("Lambda had not finished applying the code after two minutes.")
        sleep(2)
        waited += 2


def deploy(clients, identity, template_body, digests_json, zip_bytes, say,
           inventory_path=inventory.PATH, sleep=time.sleep, run_id_factory=new_run_id):
    """Create the stack and return its inventory record. Raises OpsError on any doubt."""
    previous = inventory.load(inventory_path)
    if previous is not None and previous["status"] != inventory.DELETED:
        raise OpsError(
            f"An earlier run ({previous['run_id']}) is recorded as “{previous['status']}”. "
            "Run `python -m ops teardown` and let it verify before deploying again."
        )

    say("Checking that all six names are free (read-only):")
    found = probe.probe_all(clients)
    for item in found.values():
        say(f"  {item.state:<8} {item.name}" + (f" · {item.reason}" if item.reason else ""))
    if any(item.state != probe.ABSENT for item in found.values()):
        raise OpsError(
            "Refusing to deploy. Every name must be confirmed absent first. "
            "This tool never adopts, updates or overwrites something that already exists."
        )

    run_id = run_id_factory()
    record = inventory.new(run_id, identity)
    if previous is not None:
        inventory.archive(inventory_path)
    inventory.note(record, "names confirmed absent; requesting the stack")
    inventory.save(record, inventory_path)
    say(f"Run ID: {run_id}")

    tags = contract.tags_for(run_id)
    try:
        response = clients.cloudformation.create_stack(
            StackName=contract.STACK_NAME,
            TemplateBody=template_body,
            Parameters=[
                {"ParameterKey": "OfficeTokenDigests", "ParameterValue": digests_json},
                {"ParameterKey": "RunId", "ParameterValue": run_id},
            ],
            Capabilities=list(contract.CAPABILITIES),
            Tags=[{"Key": key, "Value": value} for key, value in tags.items()],
            OnFailure="ROLLBACK",
            TimeoutInMinutes=contract.STACK_CREATE_TIMEOUT_MINUTES,
            ClientRequestToken=run_id,
        )
    except _AWS_ERRORS as error:
        record["status"] = inventory.CREATE_UNCONFIRMED
        inventory.note(record, f"CreateStack was not accepted: {failure_text(error)}")
        inventory.save(record, inventory_path)
        raise OpsError(
            f"CloudFormation did not accept the stack ({failure_text(error)}). "
            "Run `python -m ops teardown` to confirm nothing was left behind."
        ) from error

    record["stack_id"] = response["StackId"]
    inventory.note(record, "stack requested")
    inventory.save(record, inventory_path)

    try:
        final = wait_for_stack(clients.cloudformation, record["stack_id"], CREATE_IN_PROGRESS,
                               CREATE_WAIT_SECONDS, say, sleep)
        if final.ids["status"] != CREATE_SUCCESS:
            record["status"] = inventory.CREATE_FAILED
            reasons = failed_events(clients.cloudformation, record["stack_id"])
            inventory.note(record, f"creation ended as {final.ids['status']}")
            inventory.save(record, inventory_path)
            for line in reasons:
                say(f"  failed: {line}")
            raise OpsError(
                f"The stack ended as {final.ids['status']}. CloudFormation rolled back what it had created. "
                "Run `python -m ops teardown` to remove the empty stack and verify."
            )

        say("Reading back what was built:")
        problems = read_back(clients, record, say)
        if problems:
            record["status"] = inventory.DEPLOYED_UNVERIFIED
            inventory.note(record, "read-back found differences: " + "; ".join(problems))
            inventory.save(record, inventory_path)
            for line in problems:
                say(f"  problem: {contract.mask(line)}")
            raise OpsError(
                "The stack exists but does not match what was expected. It must not be used. "
                "Run `python -m ops teardown`."
            )

        record["status"] = inventory.DEPLOYED_UNVERIFIED
        inventory.save(record, inventory_path)
        upload_code(clients.lambda_, zip_bytes, record, say, sleep)
    except OpsError as error:
        if record["status"] == inventory.CREATING:
            record["status"] = inventory.CREATE_UNCONFIRMED
        inventory.note(record, f"stopped: {error}")
        inventory.save(record, inventory_path)
        raise

    record["status"] = inventory.DEPLOYED
    inventory.note(record, "deployed and verified")
    inventory.save(record, inventory_path)
    return record


def sanitized_summary(record):
    """What may be kept as evidence: names and states, no account numbers or ARNs."""
    return {
        "run_id": record["run_id"],
        "status": record["status"],
        "region": record["region"],
        "stack_name": record["stack_name"],
        "resources": sorted(item["name"] for item in record["resources"].values()),
        "code_sha256": record["code_sha256"],
        "model_id": contract.MODEL_ID,
        "started_at": record["started_at"],
        "verified_deleted_at": record["verified_deleted_at"],
        "log": record["log"],
    }
