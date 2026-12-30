"""Delete this run's stack and verify that everything it created is gone.

What it will and will not do:

- The only delete call is `DeleteStack`, addressed to the exact stack ID in
  the inventory, after the account, region, stack name, project tag and run ID
  have all been confirmed. CloudFormation removes the resources it created.
- CloudFormation deletes by name, so the stack's tags alone do not prove that
  a same-named resource is still the one this run created. Before the request,
  the stack must list nothing but the five expected names, and every resource
  that still exists must be listed by the stack, carry this run's tags and
  match the identifiers recorded at deployment. A resource that is already
  gone is fine. Anything else stops the run with nothing deleted.
- It never deletes a function, table, log group or role directly, never
  deletes by name, and never lists an account's resources to look for strays.
- If any check cannot be completed, it stops and says what is unknown. An
  error is never read as "already gone".
- With no inventory, or after a verified deletion, it only reads.

Exit status 0 means every one of the six names was confirmed absent.
"""

import time

from botocore.exceptions import BotoCoreError, ClientError

from ops import contract, inventory, probe
from ops.aws import OpsError, failure_text
from ops.deploy import failed_events, wait_for_stack

_AWS_ERRORS = (ClientError, BotoCoreError)
DELETE_WAIT_SECONDS = 600
DELETE_IN_PROGRESS = ("DELETE_IN_PROGRESS",)
BILLING_NOTE = (
    "Usage from the run (Bedrock tokens, Lambda requests, DynamoDB requests, log ingestion) "
    "can take up to a day to appear on the bill."
)


def _is_this_runs(key, item, record):
    """Does a resource that still exists carry this run's identity?"""
    if record is None:
        return False
    if probe.carries_run_tags(item, record["run_id"]):
        return True
    known = record.get("resources", {}).get(key, {})
    for identifier in ("role_id", "table_id", "creation_time"):
        if known.get(identifier) is not None and known.get(identifier) == item.ids.get(identifier):
            return True
    return False


def verify_absent(clients, record, say):
    """Read-only. Report each of the six names and return how many are not confirmed gone."""
    found = probe.probe_all(clients)
    problems = 0
    for key in contract.RESOURCE_KEYS:
        item = found[key]
        if item.state == probe.ABSENT:
            say(f"  gone      {item.name}")
            continue
        problems += 1
        if item.state == probe.UNKNOWN:
            say(f"  UNKNOWN   {item.name} · could not check: {item.reason}")
        elif _is_this_runs(key, item, record):
            say(f"  REMAINS   {item.name} · created by this run and still present")
        else:
            say(f"  EXISTS    {item.name} · not shown to belong to this run · left untouched")
    return problems


def _locate_stack(cloudformation, record):
    """Find this run's stack. Returns a Found, or None if it was never created."""
    stack_id = record.get("stack_id")
    if stack_id:
        found = probe.probe_stack(cloudformation, stack_id)
        if found.state == probe.UNKNOWN:
            raise OpsError(f"Could not read the recorded stack ({found.reason}). Nothing was deleted.")
        if found.state == probe.ABSENT:
            raise OpsError(
                "CloudFormation does not recognise the recorded stack ID in this account and region. "
                "Nothing was deleted."
            )
        return found

    # CreateStack was sent but its answer never arrived. Look by exact name
    # and accept the stack only if it carries this run's unique ID.
    found = probe.probe_stack(cloudformation)
    if found.state == probe.UNKNOWN:
        raise OpsError(f"Could not check for the stack ({found.reason}). Nothing was deleted.")
    if found.state == probe.ABSENT:
        return None
    if not probe.carries_run_tags(found, record["run_id"]):
        raise OpsError(
            "A stack with this name exists but does not carry this run's ID. "
            "It was not created by this run. Nothing was deleted."
        )
    record["stack_id"] = found.ids["stack_id"]
    return found


def _verify_resources_before_delete(clients, record):
    """Check the stack membership, fresh tags and recorded identities before requesting deletion."""
    try:
        resources = clients.cloudformation.describe_stack_resources(StackName=record["stack_id"])
    except _AWS_ERRORS as error:
        raise OpsError(f"Could not confirm stack membership ({failure_text(error)}). Nothing was deleted.") from error
    rows = resources.get("StackResources")
    if not isinstance(rows, list):
        raise OpsError("Unknown stack membership. Nothing was deleted.")

    trusted = {logical: (kind, contract.RESOURCE_NAMES[k]) for k, (logical, kind) in contract.STACK_RESOURCES.items()}
    members = set()
    for row in rows:
        logical = row.get("LogicalResourceId")
        kind, name = trusted.get(logical, (None, None))
        if not kind or row.get("ResourceType") != kind or logical in members:
            raise OpsError("Unexpected stack resource. Nothing was deleted.")
        physical = row.get("PhysicalResourceId")
        if row.get("ResourceStatus") == "DELETE_COMPLETE":
            continue
        if not physical and row.get("ResourceStatus") == "CREATE_FAILED":
            continue
        if physical != name:
            raise OpsError(f"Cannot verify the physical name of {logical}. Nothing was deleted.")
        members.add(logical)

    checks = probe.probe_all(clients, record["stack_id"])
    known = record["resources"]
    for key, item in checks.items():
        if key != "stack" and item.state == probe.ABSENT:
            # A partially rolled back stack can have fewer resources than a healthy deployment.
            continue
        if item.state != probe.PRESENT or not probe.carries_run_tags(item, record["run_id"]):
            raise OpsError(f"Ownership of {item.name} cannot be confirmed. Nothing was deleted.")
        if key == "stack":
            continue
        if contract.STACK_RESOURCES[key][0] not in members:
            raise OpsError(f"{item.name} is outside the recorded stack. Nothing was deleted.")
        if key not in known and record["status"] == inventory.DEPLOYED:
            raise OpsError(f"Missing deployment record for {item.name}. Nothing was deleted.")
        if key in known:
            fields = {
                "runtime_role": ("arn", "role_id"),
                "invoker_role": ("arn", "role_id"),
                "table": ("arn", "table_id"),
                "log_group": ("arn", "creation_time"),
                "function": ("arn", "role_arn"),
            }[key]
            for attr in fields:
                expected = known[key].get(attr)
                if expected is None or item.ids.get(attr) != expected:
                    raise OpsError(f"Identity of {item.name} changed or is unknown. Nothing was deleted.")
        if key == "function" and record.get("code_sha256"):
            if item.ids.get("code_sha256") != record["code_sha256"]:
                raise OpsError("Lambda code differs from the recorded upload. Nothing was deleted.")


def teardown(clients, identity, say, inventory_path=inventory.PATH, sleep=time.sleep):
    """Return 0 when all six names are confirmed absent, otherwise 1. Raises OpsError on doubt."""
    record = inventory.load(inventory_path)

    if record is None:
        say("No deployment is recorded for this checkout, so nothing will be deleted.")
        say("Checking the six names, read-only:")
        problems = verify_absent(clients, None, say)
        if problems:
            say(f"NOT CLEAN: {problems} name(s) exist or could not be checked. "
                "Nothing proves this checkout created them, so they were left alone.")
            return 1
        say("Nothing found under any of the six names.")
        return 0

    if record["account_id"] != identity.account or record["region"] != contract.REGION:
        raise OpsError(
            "The signed-in account or region is not the one this run was deployed to. "
            "Nothing was read or deleted."
        )
    say(f"Run ID: {record['run_id']} · recorded status: {record['status']}")

    if record["status"] == inventory.DELETED:
        say("This run was already deleted and verified. Checking again, read-only:")
        problems = verify_absent(clients, record, say)
        if problems:
            say(f"NOT CLEAN: {problems} name(s) exist or could not be checked since the last verification.")
            return 1
        say("Still clean. No delete request was sent.")
        return 0

    stack = _locate_stack(clients.cloudformation, record)
    inventory.save(record, inventory_path)

    if stack is None:
        say("No stack exists for this run. The create request never took effect.")
    elif stack.ids["status"] == "DELETE_COMPLETE":
        say("The stack is already deleted.")
    else:
        if stack.ids["status"] not in DELETE_IN_PROGRESS:
            # Ownership is proven by the unique run ID before anything is deleted.
            if not probe.carries_run_tags(stack, record["run_id"]):
                raise OpsError(
                    "The stack does not carry this run's project tag and run ID. "
                    "It will not be deleted. Nothing was deleted."
                )
            try:
                _verify_resources_before_delete(clients, record)
            except OpsError as error:
                inventory.note(record, f"stopped before any delete: {error}")
                inventory.save(record, inventory_path)
                say(f"TEARDOWN STOPPED. {error}")
                return 1
            record["delete_attempts"] += 1
            record["status"] = inventory.DELETING
            inventory.note(record, f"delete requested for the stack (attempt {record['delete_attempts']})")
            inventory.save(record, inventory_path)
            say(f"Deleting the stack by its recorded ID (was {stack.ids['status']}) ...")
            try:
                clients.cloudformation.delete_stack(
                    StackName=record["stack_id"],
                    ClientRequestToken=f"{record['run_id']}-delete-{record['delete_attempts']}",
                )
            except _AWS_ERRORS as error:
                record["status"] = inventory.DELETE_FAILED
                inventory.note(record, f"DeleteStack was refused: {failure_text(error)}")
                inventory.save(record, inventory_path)
                raise OpsError(
                    f"The delete request was refused ({failure_text(error)}). "
                    "The stack and its resources are still there."
                ) from error
        try:
            final = wait_for_stack(clients.cloudformation, record["stack_id"], DELETE_IN_PROGRESS,
                                   DELETE_WAIT_SECONDS, say, sleep)
        except OpsError:
            record["status"] = inventory.DELETE_FAILED
            inventory.note(record, "lost sight of the stack while it was deleting")
            inventory.save(record, inventory_path)
            raise
        if final.ids["status"] != "DELETE_COMPLETE":
            record["status"] = inventory.DELETE_FAILED
            inventory.note(record, f"deletion ended as {final.ids['status']}")
            inventory.save(record, inventory_path)
            for line in failed_events(clients.cloudformation, record["stack_id"]):
                say(f"  failed: {line}")
            say(f"The stack ended as {final.ids['status']}. Checking what remains:")
            verify_absent(clients, record, say)
            say("TEARDOWN NOT VERIFIED. Fix the cause above, then run this command again. "
                "Nothing is deleted outside CloudFormation.")
            return 1

    say("Verifying, read-only:")
    problems = verify_absent(clients, record, say)
    if problems:
        record["status"] = inventory.DELETE_FAILED
        inventory.note(record, f"{problems} name(s) not confirmed absent after deletion")
        inventory.save(record, inventory_path)
        say(f"TEARDOWN NOT VERIFIED: {problems} name(s) remain or could not be checked.")
        return 1

    record["status"] = inventory.DELETED
    record["verified_deleted_at"] = inventory.utc_now()
    inventory.note(record, "all six names confirmed absent")
    inventory.save(record, inventory_path)
    say("Teardown verified: all six names are confirmed absent.")
    say(BILLING_NOTE)
    return 0
