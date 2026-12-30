"""Deployment-safety regressions from Codex's independent review of 2026-12-29.

Part one holds Codex's fifteen checks, moved here from its private review file
so that CI runs them. Nine of the fifteen failed against the tooling as Claude
Code first wrote it, and all pass with Codex's patch applied.

Part two was added by Claude Code while reviewing that patch, for the branches
the fifteen did not reach: what a stack lists after a rollback, a stack that
lists something unexpected, membership that cannot be read, changed function
code, a missing identity record and malformed log-group answers.

Everything runs against temporary files, the in-memory AWS in `fake_aws.py`
and synthetic data. A test that opened a network connection would fail.
"""

import io
import json
import socket
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from fake_aws import ACCOUNT, USER_ARN, FakeCloud
from ops import contract, inventory, package, preflight, probe
from ops.aws import Identity, OpsError
from ops.deploy import deploy
from ops.live import CallLedger
from ops.teardown import teardown
from referral_desk.backends import BackendError
from test_infra_template import properties

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = (ROOT / "infra" / "template.yaml").read_text(encoding="utf-8")
DIGESTS = json.dumps({"a" * 64: "office-a", "b" * 64: "office-b"})


def quiet(*_):
    return None


@pytest.fixture(autouse=True)
def offline_only(monkeypatch):
    def no_network(*args, **kwargs):
        raise AssertionError("These checks must run without a network.")

    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.delenv("AWS_DEFAULT_PROFILE", raising=False)


# === Part one: Codex's fifteen checks ===============================================


@pytest.fixture
def deployed(tmp_path):
    cloud = FakeCloud()
    identity = Identity(ACCOUNT, USER_ARN)
    path = tmp_path / "inventory.json"
    record = deploy(cloud.clients(), identity, TEMPLATE, DIGESTS, package.build(tmp_path / "build.zip"),
                    quiet, inventory_path=path, sleep=quiet)
    assert record["status"] == inventory.DEPLOYED
    cloud.calls.clear()

    def clean():
        return teardown(cloud.clients(), identity, quiet, inventory_path=path, sleep=quiet)

    return cloud, path, clean


def test_normal_cleanup_and_repeat_use_one_recorded_stack(deployed):
    cloud, path, clean = deployed
    stack_id = inventory.load(path)["stack_id"]
    assert clean() == clean() == 0
    calls = cloud.made("cloudformation", "delete_stack")
    assert len(calls) == 1 and calls[0][2]["StackName"] == stack_id
    assert inventory.load(path)["status"] == inventory.DELETED


@pytest.mark.parametrize("problem", [
    "stack_tags_changed", "table_replaced", "role_replaced_with_matching_tags",
    "log_group_recreated", "unreadable_table", "unreadable_function_tags",
])
def test_disputed_ownership_stops_before_delete(deployed, problem):
    cloud, path, clean = deployed
    if problem == "stack_tags_changed":
        cloud.live_stack()["Tags"] = []
    elif problem == "table_replaced":
        cloud.tables[contract.TABLE_NAME].update(TableId="other-id", Tags={"project": "elsewhere"})
    elif problem == "role_replaced_with_matching_tags":
        cloud.roles[contract.RUNTIME_ROLE_NAME]["RoleId"] = "other-id"
    elif problem == "log_group_recreated":
        cloud.log_groups[contract.LOG_GROUP_NAME]["creationTime"] += 1000
    elif problem == "unreadable_table":
        cloud.fail("dynamodb", "describe_table")
    else:
        cloud.fail("lambda", "list_tags")
    try:
        result = clean()
    except OpsError:
        result = 1
    assert not cloud.made("cloudformation", "delete_stack"), problem
    assert result != 0 and inventory.load(path)["status"] != inventory.DELETED


def test_unexpected_log_response_is_unknown():
    class BadPage:
        def describe_log_groups(self, **request):
            return {"ResponseMetadata": {"HTTPStatusCode": 200}}

    assert probe.probe_log_group(BadPage()).state == probe.UNKNOWN


def test_an_explicit_empty_log_group_list_is_absent():
    class EmptyPage:
        def describe_log_groups(self, **request):
            return {"logGroups": []}

    assert probe.probe_log_group(EmptyPage()).state == probe.ABSENT


def test_two_clients_for_one_run_respect_the_limit(tmp_path):
    path = tmp_path / "ledger.json"
    a, b = CallLedger(path, "run-a", 2), CallLedger(path, "run-a", 2)
    assert a.claim() == 1 and b.claim() == 2
    with pytest.raises(BackendError):
        a.claim()


def test_stale_process_cannot_reset_a_new_runs_counter(tmp_path):
    path = tmp_path / "ledger.json"
    old, current = CallLedger(path, "run-a", 40), CallLedger(path, "run-b", 40)
    old.claim()
    for _ in range(40):
        current.claim()
    with pytest.raises(BackendError):
        current.claim()
    try:
        old.used()
    except (BackendError, OpsError):
        pass
    assert current.used() == 40
    with pytest.raises(BackendError):
        current.claim()


def _import_handler(folder):
    handler = properties("BackendFunction")["Handler"]
    code = """import importlib, os, sys, pathlib
sys.path.insert(0, os.getcwd())
module, name = sys.argv[1].rsplit('.', 1)
source = importlib.import_module(module)
assert pathlib.Path(source.__file__).resolve().is_relative_to(os.getcwd())
assert callable(getattr(source, name))
"""
    child = subprocess.run([sys.executable, "-I", "-B", "-c", code, handler], cwd=folder,
                           capture_output=True, text=True, timeout=10)
    assert child.returncode == 0, child.stderr


def test_inline_lambda_entrypoint(tmp_path):
    # CloudFormation writes inline Python code to index.py.
    (tmp_path / "index.py").write_text(properties("BackendFunction")["Code"]["ZipFile"])
    _import_handler(tmp_path)


def test_final_lambda_entrypoint(tmp_path):
    data = package.build(tmp_path / "package.zip")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for name in archive.namelist():
            assert not Path(name).is_absolute() and ".." not in Path(name).parts
        archive.extractall(tmp_path / "extracted")
    _import_handler(tmp_path / "extracted")


class PriceList:
    """Shape of the standard input and output products Codex observed in us-east-1."""

    def __init__(self, swap=False):
        rates = ["0.0003300000", "0.0027500000"]
        if swap:
            rates.reverse()
        self.products = []
        for side, price in zip(["input", "output"], rates):
            attrs = {"model": "Nova 2.0 Lite", "regionCode": "us-east-1",
                     "usagetype": f"USE1-Nova2.0Lite-{side}-tokens",
                     "inferenceType": side.capitalize() + " tokens", "operation": ""}
            dim = {"unit": "1K tokens", "pricePerUnit": {"USD": price}}
            self.products.append({"product": {"attributes": attrs},
                                  "terms": {"OnDemand": {"term": {"priceDimensions": {"id": dim}}}}})

    def get_products(self, **request):
        assert request["ServiceCode"] == "AmazonBedrock"
        products = self.products
        for constraint in request.get("Filters", []):
            if constraint["Type"] == "TERM_MATCH":
                products = [p for p in products
                            if p["product"]["attributes"].get(constraint["Field"]) == constraint["Value"]]
        return {"PriceList": [json.dumps(p) for p in products]}


def test_actual_aws_model_spelling_and_standard_prices():
    assert preflight.read_prices(PriceList())[0] is True


def test_input_and_output_prices_are_not_interchangeable():
    assert preflight.read_prices(PriceList(swap=True))[0] is False


# === Part two: added by Claude Code while reviewing the patch =======================


@pytest.fixture
def live_run(tmp_path):
    """A verified deployment in the in-memory AWS, keeping what teardown prints."""
    cloud, identity, path, said = FakeCloud(), Identity(ACCOUNT, USER_ARN), tmp_path / "inventory.json", []
    deploy(cloud.clients(), identity, TEMPLATE, DIGESTS, package.build(tmp_path / "build.zip"),
           quiet, inventory_path=path, sleep=quiet)
    cloud.calls.clear()

    def clean():
        return teardown(cloud.clients(), identity, said.append, inventory_path=path, sleep=quiet)

    return SimpleNamespace(cloud=cloud, path=path, clean=clean, said=said)


def rows(cloud):
    return cloud.live_stack()["_rows"]


def assert_stopped_with_nothing_deleted(run, reason):
    before = inventory.load(run.path)["status"]
    assert run.clean() == 1
    assert run.cloud.mutations() == [], "no request that changes AWS may be sent"
    after = inventory.load(run.path)
    assert after["status"] == before, "a stopped teardown leaves the run open"
    assert "stopped before any delete" in after["log"][-1]["event"], "the stop is kept in the private record"
    stopped = [line for line in run.said if line.startswith("TEARDOWN STOPPED.")]
    assert len(stopped) == 1 and reason in stopped[0] and stopped[0].endswith("Nothing was deleted.")
    assert ACCOUNT not in "\n".join(run.said) and ACCOUNT not in json.dumps(after["log"])


def _an_extra_resource(stack_rows):
    stack_rows.append({"LogicalResourceId": "SomethingElse", "ResourceType": "AWS::S3::Bucket",
                       "PhysicalResourceId": "a-bucket", "ResourceStatus": "CREATE_COMPLETE"})


def _another_type(stack_rows):
    stack_rows[0]["ResourceType"] = "AWS::S3::Bucket"


def _another_name(stack_rows):
    stack_rows[1]["PhysicalResourceId"] = contract.TABLE_NAME + "-2"


def _listed_twice(stack_rows):
    stack_rows.append(dict(stack_rows[0]))


@pytest.mark.parametrize("tamper, reason", [
    (_an_extra_resource, "Unexpected stack resource"), (_another_type, "Unexpected stack resource"),
    (_another_name, "Cannot verify the physical name"), (_listed_twice, "Unexpected stack resource"),
])
def test_a_stack_that_lists_anything_but_the_five_named_resources_is_not_deleted(live_run, tamper, reason):
    tamper(rows(live_run.cloud))
    assert_stopped_with_nothing_deleted(live_run, reason)


def test_membership_that_cannot_be_read_stops_the_delete_and_can_be_retried(live_run):
    live_run.cloud.fail("cloudformation", "describe_stack_resources")
    assert_stopped_with_nothing_deleted(live_run, "Could not confirm stack membership (AccessDenied")

    live_run.cloud.heal("cloudformation", "describe_stack_resources")
    assert live_run.clean() == 0
    assert len(live_run.cloud.made("cloudformation", "delete_stack")) == 1
    assert inventory.load(live_run.path)["status"] == inventory.DELETED


def test_an_answer_without_a_resource_list_is_unknown_membership(live_run):
    live_run.cloud._cloudformation_describe_stack_resources = lambda StackName: {"ResponseMetadata": {}}
    assert_stopped_with_nothing_deleted(live_run, "Unknown stack membership")


@pytest.mark.parametrize("how", ["row_removed", "row_says_deleted"])
def test_a_resource_the_stack_no_longer_lists_is_not_taken_for_this_runs(live_run, how):
    # The table still exists and still carries this run's tags, but the stack
    # does not claim it, so a stack deletion is not this tool's call to make.
    stack_rows = rows(live_run.cloud)
    table_row = next(row for row in stack_rows if row["LogicalResourceId"] == "DraftsTable")
    if how == "row_removed":
        stack_rows.remove(table_row)
    else:
        table_row["ResourceStatus"] = "DELETE_COMPLETE"
    assert_stopped_with_nothing_deleted(live_run, "is outside the recorded stack")


def test_function_code_that_is_not_the_recorded_upload_stops_the_delete(live_run):
    live_run.cloud.functions[contract.FUNCTION_NAME]["CodeSha256"] = "c29tZW9uZSBlbHNlJ3MgY29kZQ=="
    assert_stopped_with_nothing_deleted(live_run, "Lambda code differs from the recorded upload")


@pytest.mark.parametrize("damage, reason", [
    (lambda resources: resources.pop("table"), "Missing deployment record"),
    (lambda resources: resources["table"].update(table_id=None), "changed or is unknown"),
    (lambda resources: resources["invoker_role"].pop("role_id"), "changed or is unknown"),
])
def test_a_resource_with_no_recorded_identity_is_not_deleted_on_its_name_alone(live_run, damage, reason):
    record = inventory.load(live_run.path)
    damage(record["resources"])
    inventory.save(record, live_run.path)
    assert_stopped_with_nothing_deleted(live_run, reason)


def test_a_resource_that_is_already_gone_does_not_block_cleanup(live_run):
    # Removed outside the stack. CloudFormation still lists it as created.
    live_run.cloud.tables.clear()
    assert live_run.clean() == 0
    assert len(live_run.cloud.made("cloudformation", "delete_stack")) == 1
    assert inventory.load(live_run.path)["status"] == inventory.DELETED


@pytest.mark.parametrize("failed_row", ["DELETE_COMPLETE", "CREATE_FAILED"])
def test_a_rolled_back_stack_lists_only_deleted_resources_and_is_still_removed(tmp_path, failed_row):
    cloud, identity, path = FakeCloud(), Identity(ACCOUNT, USER_ARN), tmp_path / "inventory.json"
    cloud.create_outcome = "ROLLBACK_COMPLETE"
    with pytest.raises(OpsError):
        deploy(cloud.clients(), identity, TEMPLATE, DIGESTS, b"PK-never-uploaded", quiet,
               inventory_path=path, sleep=quiet)

    listed = rows(cloud)
    assert len(listed) == 5 and all(row["ResourceStatus"] == "DELETE_COMPLETE" for row in listed)
    never_named = next(row for row in listed if row["LogicalResourceId"] == "BackendFunction")
    assert never_named["PhysicalResourceId"] == ""
    never_named["ResourceStatus"] = failed_row

    assert teardown(cloud.clients(), identity, quiet, inventory_path=path, sleep=quiet) == 0
    assert len(cloud.made("cloudformation", "delete_stack")) == 1
    assert inventory.load(path)["status"] == inventory.DELETED


def test_a_retry_after_a_partial_deletion_checks_identities_again(live_run):
    live_run.cloud.delete_keeps = {"table"}
    assert live_run.clean() == 1
    listed = {row["LogicalResourceId"]: row["ResourceStatus"] for row in rows(live_run.cloud)}
    assert listed.pop("DraftsTable") == "DELETE_FAILED" and set(listed.values()) == {"DELETE_COMPLETE"}

    # Before the retry, the name comes to hold a different table with the same tags.
    live_run.cloud.tables[contract.TABLE_NAME]["TableId"] = "a-different-table"
    live_run.cloud.delete_keeps = set()
    live_run.said.clear()
    live_run.cloud.calls.clear()
    assert_stopped_with_nothing_deleted(live_run, "changed or is unknown")  # no second delete request


@pytest.mark.parametrize("page", [
    None, [], {"logGroups": "none"}, {"logGroups": ["a name, not a record"]}, {"logGroups": [{"arn": "no-name"}]},
    {"logGroups": [], "nextToken": ""}, {"logGroups": [], "nextToken": 7},
])
def test_a_malformed_log_group_answer_is_unknown_never_absent(page):
    class Answer:
        def describe_log_groups(self, **request):
            return page

    assert probe.probe_log_group(Answer()).state == probe.UNKNOWN


def test_the_package_is_reproducible_and_its_entry_module_only_forwards(tmp_path):
    first, second = package.build(tmp_path / "one.zip"), package.build(tmp_path / "two.zip")
    assert first == second, "the same source must give the same digest"
    with zipfile.ZipFile(io.BytesIO(first)) as archive:
        names = archive.namelist()
        assert archive.read("index.py") == b"from referral_desk.lambda_handler import handler\n"
    assert names[0] == "index.py" and len(names) == len(package.package_files()) + 1
    assert properties("BackendFunction")["Handler"] == "index.handler"
