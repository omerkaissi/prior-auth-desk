"""Deployment and teardown against an in-memory AWS. No real call is possible.

The cases the review asked for are all here: access denied, wrong owner,
missing stack, partial failure, successful cleanup and a second cleanup.
"""

import base64
import hashlib
import json
import re
import stat
from pathlib import Path

import pytest

from fake_aws import ACCOUNT, OTHER_ACCOUNT, USER_ARN, FakeCloud, access_denied, client_error
from ops import contract, inventory, probe
from ops.aws import Identity, OpsError
from ops.deploy import deploy
from ops.teardown import teardown

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = (ROOT / "infra" / "template.yaml").read_text(encoding="utf-8")
DIGESTS = json.dumps({"a" * 64: "office-a", "b" * 64: "office-b"})
ZIP = b"PK-fictional-package-bytes"
ACCOUNT_NUMBER = re.compile(r"\d{12}")


@pytest.fixture
def cloud():
    return FakeCloud()


@pytest.fixture
def identity():
    return Identity(account=ACCOUNT, arn=USER_ARN)


@pytest.fixture
def record_path(tmp_path):
    return tmp_path / ".secrets" / "aws-deployment.json"


@pytest.fixture
def said():
    return []


@pytest.fixture
def run_deploy(cloud, identity, record_path, said):
    def run():
        return deploy(cloud.clients(), identity, TEMPLATE, DIGESTS, ZIP, said.append,
                      inventory_path=record_path, sleep=lambda seconds: None)

    return run


@pytest.fixture
def run_teardown(cloud, identity, record_path, said):
    def run(as_identity=None):
        return teardown(cloud.clients(), as_identity or identity, said.append,
                        inventory_path=record_path, sleep=lambda seconds: None)

    return run


def everything(cloud):
    return [cloud.live_stack(), cloud.functions, cloud.tables, cloud.log_groups, cloud.roles]


# --- Deployment --------------------------------------------------------------------


def test_deploy_creates_one_tagged_stack_and_records_exactly_what_it_built(cloud, run_deploy, record_path):
    record = run_deploy()

    (create,) = cloud.made("cloudformation", "create_stack")
    sent = create[2]
    assert sent["StackName"] == "prior-auth-desk-demo"
    assert sent["Capabilities"] == ["CAPABILITY_NAMED_IAM"]
    assert sent["OnFailure"] == "ROLLBACK"
    assert "RoleARN" not in sent, "no CloudFormation service role may be passed"
    assert sent["ClientRequestToken"] == record["run_id"]
    assert {tag["Key"]: tag["Value"] for tag in sent["Tags"]} == {
        "project": "prior-auth-desk", "run-id": record["run_id"]}
    parameters = {item["ParameterKey"]: item["ParameterValue"] for item in sent["Parameters"]}
    assert parameters == {"OfficeTokenDigests": DIGESTS, "RunId": record["run_id"]}
    assert re.fullmatch(r"run-\d{8}t\d{6}z-[0-9a-f]{8}", record["run_id"])

    # Only two things change AWS: the stack request and the code upload.
    assert [call[:2] for call in cloud.mutations()] == [
        ("cloudformation", "create_stack"), ("lambda", "update_function_code")]
    assert cloud.made("lambda", "update_function_code")[0][2]["FunctionName"] == "prior-auth-desk-demo-backend"

    saved = inventory.load(record_path)
    assert saved["status"] == "deployed" and saved["account_id"] == ACCOUNT
    assert saved["stack_id"].startswith("arn:aws:cloudformation:us-east-1:")
    assert saved["code_sha256"] == base64.b64encode(hashlib.sha256(ZIP).digest()).decode()
    assert saved["resources"]["table"]["table_id"] and saved["resources"]["runtime_role"]["role_id"]
    assert set(saved["resources"]) == set(contract.RESOURCE_KEYS)
    assert stat.S_IMODE(record_path.stat().st_mode) == 0o600


@pytest.mark.parametrize("taken", contract.RESOURCE_KEYS)
def test_deploy_refuses_when_any_of_the_six_names_exists(cloud, run_deploy, record_path, taken):
    if taken == "stack":
        cloud.create_outcome = "ROLLBACK_COMPLETE"
        cloud.clients().cloudformation.create_stack(StackName=contract.STACK_NAME, Tags=[])
        cloud.clients().cloudformation.describe_stacks(StackName=contract.STACK_NAME)
        cloud.clients().cloudformation.describe_stacks(StackName=contract.STACK_NAME)
        cloud.calls.clear()
    else:
        cloud.add_resources({"project": "someone-else"}, keys=[taken])

    with pytest.raises(OpsError, match="never adopts"):
        run_deploy()
    assert cloud.mutations() == []
    assert not record_path.exists()


@pytest.mark.parametrize("service, operation", [
    ("cloudformation", "describe_stacks"), ("lambda", "get_function_configuration"),
    ("dynamodb", "describe_table"), ("logs", "describe_log_groups"), ("iam", "get_role"),
])
def test_deploy_refuses_when_a_name_cannot_be_checked(cloud, run_deploy, record_path, service, operation):
    cloud.fail(service, operation)
    with pytest.raises(OpsError, match="confirmed absent"):
        run_deploy()
    assert cloud.mutations() == []
    assert not record_path.exists()


def test_deploy_refuses_while_an_earlier_run_is_still_open(cloud, run_deploy):
    run_deploy()
    cloud.calls.clear()
    with pytest.raises(OpsError, match="earlier run"):
        run_deploy()
    assert cloud.calls == [], "nothing may be read or changed before the earlier run is closed"


def test_a_rolled_back_creation_is_reported_and_nothing_is_uploaded(cloud, run_deploy, record_path, said):
    cloud.create_outcome = "ROLLBACK_COMPLETE"
    with pytest.raises(OpsError, match="ROLLBACK_COMPLETE"):
        run_deploy()
    assert cloud.made("lambda", "update_function_code") == []
    assert inventory.load(record_path)["status"] == "create_failed"
    failure = [line for line in said if line.startswith("  failed:")]
    assert failure and "BackendFunction" in failure[0] and "<account>" in failure[0]


def test_a_refused_create_request_still_leaves_a_record_for_teardown(cloud, run_deploy, record_path):
    cloud.fail("cloudformation", "create_stack")
    with pytest.raises(OpsError, match="did not accept"):
        run_deploy()
    saved = inventory.load(record_path)
    assert saved["status"] == "create_unconfirmed" and saved["stack_id"] is None
    assert ACCOUNT not in json.dumps(saved["log"])


def _drop_boundary(cloud):
    cloud.roles[contract.RUNTIME_ROLE_NAME].pop("PermissionsBoundary")


def _attach_policy(cloud):
    cloud.roles[contract.INVOKER_ROLE_NAME]["Attached"].append({"PolicyName": "AdministratorAccess"})


def _foreign_tags(cloud):
    cloud.tables[contract.TABLE_NAME]["Tags"]["run-id"] = "run-00000000t000000z-deadbeef"


def _wrong_execution_role(cloud):
    cloud.functions[contract.FUNCTION_NAME]["Role"] = contract.role_arn(ACCOUNT, "some-other-role")


@pytest.mark.parametrize("tamper, expected", [
    (_drop_boundary, "permissions boundary"), (_attach_policy, "attached managed policies"),
    (_foreign_tags, "tags not confirmed"), (_wrong_execution_role, "unexpected role"),
])
def test_a_stack_that_does_not_match_the_contract_is_not_used(cloud, run_deploy, record_path, said, tamper, expected):
    cloud.after_create = tamper
    with pytest.raises(OpsError, match="must not be used"):
        run_deploy()
    assert cloud.made("lambda", "update_function_code") == []
    assert inventory.load(record_path)["status"] == "deployed_unverified"
    assert any(expected in line for line in said)


def test_unreadable_tags_fail_the_read_back_instead_of_being_assumed(cloud, run_deploy):
    cloud.fail("lambda", "list_tags")
    # The function exists only after creation, so this error is first met in the read-back.
    with pytest.raises(OpsError, match="must not be used"):
        run_deploy()


# --- Teardown: success and a second cleanup ---------------------------------------


def test_successful_cleanup_deletes_by_recorded_id_and_verifies_all_six_names(
        cloud, run_deploy, run_teardown, record_path, said):
    record = run_deploy()
    cloud.calls.clear()

    assert run_teardown() == 0
    (delete,) = cloud.made("cloudformation", "delete_stack")
    assert delete[2]["StackName"] == record["stack_id"], "the stack is deleted by its exact ID, never by name"
    assert cloud.mutations() == [delete]
    assert everything(cloud) == [None, {}, {}, {}, {}]
    saved = inventory.load(record_path)
    assert saved["status"] == "deleted" and saved["verified_deleted_at"]
    assert sum(line.startswith("  gone") for line in said) == 6
    assert "Teardown verified: all six names are confirmed absent." in said
    assert any("up to a day" in line for line in said)


def test_a_second_cleanup_only_reads(cloud, run_deploy, run_teardown, said):
    run_deploy()
    assert run_teardown() == 0
    cloud.calls.clear()
    said.clear()

    assert run_teardown() == 0
    assert cloud.mutations() == []
    assert "Still clean. No delete request was sent." in said


def test_a_new_run_can_start_after_a_verified_cleanup_and_the_old_record_is_kept(
        cloud, run_deploy, run_teardown, record_path):
    first = run_deploy()
    run_teardown()
    second = run_deploy()
    assert second["run_id"] != first["run_id"]
    archived = record_path.with_name(f"aws-deployment-{first['run_id']}.json")
    assert json.loads(archived.read_text())["status"] == "deleted"


# --- Teardown: access denied -------------------------------------------------------


def test_access_denied_while_finding_the_stack_stops_before_any_delete(cloud, run_deploy, run_teardown, record_path, said):
    run_deploy()
    cloud.calls.clear()
    cloud.fail("cloudformation", "describe_stacks")

    with pytest.raises(OpsError, match="Nothing was deleted"):
        run_teardown()
    assert cloud.mutations() == []
    assert inventory.load(record_path)["status"] == "deployed"
    assert not any("verified" in line.lower() for line in said)
    assert cloud.functions and cloud.tables, "the resources are untouched"


def test_a_refused_delete_is_reported_as_a_failure_not_a_success(cloud, run_deploy, run_teardown, record_path, said):
    run_deploy()
    cloud.fail("cloudformation", "delete_stack")

    with pytest.raises(OpsError, match="still there"):
        run_teardown()
    assert inventory.load(record_path)["status"] == "delete_failed"
    assert not any("Teardown verified" in line for line in said)
    assert cloud.live_stack() is not None and cloud.roles


@pytest.mark.parametrize("service, operation, name", [
    ("iam", "get_role", "prior-auth-desk-demo-runtime"),
    ("logs", "describe_log_groups", "/aws/lambda/prior-auth-desk-demo-backend"),
    ("dynamodb", "describe_table", "prior-auth-desk-demo-drafts"),
    ("lambda", "get_function_configuration", "prior-auth-desk-demo-backend"),
])
def test_a_check_that_fails_after_deletion_is_unknown_never_gone(
        cloud, run_deploy, run_teardown, record_path, said, service, operation, name):
    run_deploy()
    said.clear()
    cloud.errors[(service, operation)] = lambda kwargs: (
        access_denied(operation) if cloud.made("cloudformation", "delete_stack") else None)

    assert run_teardown() == 1
    assert any(line.startswith("  UNKNOWN") and name in line for line in said)
    assert not any("Teardown verified" in line for line in said)
    assert inventory.load(record_path)["status"] == "delete_failed"

    # Once the check works again, a re-run verifies without sending another delete.
    cloud.heal(service, operation)
    assert run_teardown() == 0
    assert len(cloud.made("cloudformation", "delete_stack")) == 1


# --- Teardown: wrong owner ---------------------------------------------------------


def test_a_different_account_is_refused_before_anything_is_read(cloud, run_deploy, run_teardown):
    run_deploy()
    cloud.calls.clear()
    stranger = Identity(account=OTHER_ACCOUNT, arn=USER_ARN.replace(ACCOUNT, OTHER_ACCOUNT))
    with pytest.raises(OpsError, match="not the one this run was deployed to"):
        run_teardown(as_identity=stranger)
    assert cloud.calls == []


def test_a_stack_without_this_runs_id_is_not_deleted(cloud, run_deploy, run_teardown):
    run_deploy()
    cloud.live_stack()["Tags"] = [{"Key": "project", "Value": "prior-auth-desk"},
                                  {"Key": "run-id", "Value": "run-00000000t000000z-deadbeef"}]
    with pytest.raises(OpsError, match="will not be deleted"):
        run_teardown()
    assert cloud.made("cloudformation", "delete_stack") == []
    assert cloud.live_stack() is not None


def _unconfirmed_record(record_path, identity, run_id="run-20261229t220000z-0a0b0c0d"):
    record = inventory.new(run_id, identity)
    record["status"] = inventory.CREATE_UNCONFIRMED
    inventory.save(record, record_path)
    return record


def _someone_elses_stack(cloud, run_id):
    cloud.clients().cloudformation.create_stack(
        StackName=contract.STACK_NAME,
        Tags=[{"Key": "project", "Value": "prior-auth-desk"}, {"Key": "run-id", "Value": run_id}])
    cloud.calls.clear()


def test_a_same_named_stack_from_another_run_is_never_adopted_for_deletion(cloud, identity, record_path, run_teardown):
    _unconfirmed_record(record_path, identity)
    _someone_elses_stack(cloud, "run-20260101t000000z-ffffffff")

    with pytest.raises(OpsError, match="not created by this run"):
        run_teardown()
    assert cloud.mutations() == []
    assert cloud.live_stack() is not None and cloud.tables


def test_a_stack_whose_create_answer_was_lost_is_recognised_by_its_run_id(cloud, identity, record_path, run_teardown):
    record = _unconfirmed_record(record_path, identity)
    _someone_elses_stack(cloud, record["run_id"])  # same run ID: it is this run's stack

    assert run_teardown() == 0
    (delete,) = cloud.made("cloudformation", "delete_stack")
    assert delete[2]["StackName"].startswith("arn:aws:cloudformation:")
    assert inventory.load(record_path)["status"] == "deleted"


def test_an_unrecognised_stack_id_is_treated_as_the_wrong_place(cloud, identity, record_path, run_teardown):
    record = _unconfirmed_record(record_path, identity)
    record["stack_id"] = f"arn:aws:cloudformation:us-east-1:{ACCOUNT}:stack/prior-auth-desk-demo/not-a-real-id"
    inventory.save(record, record_path)
    with pytest.raises(OpsError, match="does not recognise"):
        run_teardown()
    assert cloud.mutations() == []


# --- Teardown: missing stack -------------------------------------------------------


def test_with_no_record_and_nothing_deployed_it_only_reads_and_reports_clean(cloud, run_teardown, said):
    assert run_teardown() == 0
    assert cloud.mutations() == []
    assert "Nothing found under any of the six names." in said


def test_with_no_record_a_stray_resource_is_reported_and_left_alone(cloud, run_teardown, said):
    cloud.add_resources({"project": "unrelated"}, keys=["table", "log_group"])
    assert run_teardown() == 1
    assert cloud.mutations() == []
    assert cloud.tables and cloud.log_groups
    assert sum("left untouched" in line for line in said) == 2


def test_a_recorded_run_whose_stack_never_existed_is_closed_without_a_delete(cloud, identity, record_path, run_teardown):
    _unconfirmed_record(record_path, identity)
    assert run_teardown() == 0
    assert cloud.mutations() == []
    assert inventory.load(record_path)["status"] == "deleted"


def test_a_rolled_back_stack_is_removed_and_verified(cloud, run_deploy, run_teardown, record_path):
    cloud.create_outcome = "ROLLBACK_COMPLETE"
    with pytest.raises(OpsError):
        run_deploy()
    assert run_teardown() == 0
    assert len(cloud.made("cloudformation", "delete_stack")) == 1
    assert inventory.load(record_path)["status"] == "deleted"


# --- Teardown: partial failure -----------------------------------------------------


def test_a_partial_deletion_names_what_remains_and_can_be_retried(cloud, run_deploy, run_teardown, record_path, said):
    run_deploy()
    said.clear()
    cloud.delete_keeps = {"table", "log_group"}

    assert run_teardown() == 1
    assert any(line.startswith("  failed: DraftsTable · DELETE_FAILED") for line in said)
    # The failed stack itself is still there, with the two resources it could not remove.
    remains = [line for line in said if line.startswith("  REMAINS")]
    assert [line.split()[1] for line in remains] == [
        "prior-auth-desk-demo", "prior-auth-desk-demo-drafts", "/aws/lambda/prior-auth-desk-demo-backend"]
    assert all("created by this run" in line for line in remains)
    assert sum(line.startswith("  gone") for line in said) == 3
    assert "Teardown verified: all six names are confirmed absent." not in said
    assert inventory.load(record_path)["status"] == "delete_failed"
    # Nothing was deleted outside CloudFormation to "help".
    assert cloud.tables and cloud.log_groups

    cloud.delete_keeps = set()
    assert run_teardown() == 0
    tokens = [call[2]["ClientRequestToken"] for call in cloud.made("cloudformation", "delete_stack")]
    assert len(tokens) == 2 and len(set(tokens)) == 2
    assert inventory.load(record_path)["status"] == "deleted"


# --- Across everything -------------------------------------------------------------


def test_nothing_printed_or_kept_as_evidence_contains_an_account_number(cloud, run_deploy, run_teardown, record_path, said):
    from ops.deploy import sanitized_summary

    cloud.create_outcome = "ROLLBACK_COMPLETE"
    with pytest.raises(OpsError):
        run_deploy()
    run_teardown()
    cloud.create_outcome = "CREATE_COMPLETE"
    run_deploy()
    cloud.delete_keeps = {"function"}
    run_teardown()
    cloud.delete_keeps = set()
    cloud.fail("iam", "get_role")
    run_teardown()

    assert len(said) > 30
    assert not ACCOUNT_NUMBER.search("\n".join(said))
    assert not ACCOUNT_NUMBER.search(json.dumps(sanitized_summary(inventory.load(record_path))))


def test_the_tooling_stays_inside_the_developers_deployment_policy(cloud, run_deploy, run_teardown):
    policy_file = ROOT / "private" / "PriorAuthDeskDeploy.template.json"
    if not policy_file.is_file():
        pytest.skip("the private policy template is not in this checkout")
    allowed = set()
    for statement in json.loads(policy_file.read_text())["Statement"]:
        actions = statement["Action"]
        allowed.update([actions] if isinstance(actions, str) else actions)

    run_deploy()
    cloud.delete_keeps = {"table"}
    run_teardown()
    cloud.delete_keeps = set()
    run_teardown()
    run_teardown()

    used = cloud.actions_used()
    assert used - allowed == set()
    for forbidden in ("lambda:InvokeFunction", "bedrock:InvokeModel", "cloudformation:UpdateStack",
                      "cloudformation:CreateChangeSet", "iam:AttachRolePolicy", "iam:PutRolePermissionsBoundary"):
        assert forbidden not in allowed, f"the developer policy should not grant {forbidden}"


# --- The read-only checks themselves ------------------------------------------------


@pytest.mark.parametrize("service, operation, key", [
    ("cloudformation", "describe_stacks", "stack"), ("lambda", "get_function_configuration", "function"),
    ("dynamodb", "describe_table", "table"), ("logs", "describe_log_groups", "log_group"),
    ("iam", "get_role", "runtime_role"),
])
@pytest.mark.parametrize("error", [
    access_denied(), client_error("ThrottlingException", "Rate exceeded"),
    client_error("ValidationError", "1 validation error detected"), client_error("InternalFailure", "try later"),
])
def test_only_an_exact_not_found_answer_counts_as_absent(cloud, service, operation, key, error):
    assert probe.probe_all(cloud.clients())[key].state == probe.ABSENT
    cloud.fail(service, operation, error)
    found = probe.probe_all(cloud.clients())[key]
    assert found.state == probe.UNKNOWN and found.reason


def test_the_log_group_check_reads_every_page_and_matches_the_exact_name(cloud):
    logs = cloud.clients().logs
    assert probe.probe_log_group(logs).state == probe.ABSENT, "longer names sharing the prefix are not a match"
    assert len(cloud.made("logs", "describe_log_groups")) == 2

    cloud.add_resources({"project": "prior-auth-desk", "run-id": "r"}, keys=["log_group"])
    found = probe.probe_log_group(logs)
    assert found.state == probe.PRESENT and found.tags["run-id"] == "r"
    assert not found.ids["arn"].endswith(":*")


def test_a_failed_later_page_is_unknown_even_if_earlier_pages_were_empty(cloud):
    cloud.add_resources({"project": "prior-auth-desk"}, keys=["log_group"])
    cloud.errors[("logs", "describe_log_groups")] = lambda kwargs: (
        client_error("ThrottlingException", "Rate exceeded") if kwargs.get("nextToken") == "2" else None)
    found = probe.probe_log_group(cloud.clients().logs)
    assert found.state == probe.UNKNOWN and "Throttling" in found.reason
