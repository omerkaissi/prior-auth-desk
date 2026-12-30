"""The CloudFormation template, compared offline with the contract and the IAM policies.

The two policy templates are private, sanitized copies with ACCOUNT_ID in
place of the account number. Where they are not present (for example in CI),
the comparisons that need them are skipped and the rest still run.
"""

import json
import re
from pathlib import Path

import pytest
import yaml

from ops import contract
from referral_desk import aws_settings

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE_TEXT = (ROOT / "infra" / "template.yaml").read_text(encoding="utf-8")
BOUNDARY_FILE = ROOT / "private" / "PriorAuthDeskRoleBoundary.template.json"
DEPLOY_FILE = ROOT / "private" / "PriorAuthDeskDeploy.template.json"
ACCOUNT = "ACCOUNT_ID"


class _Loader(yaml.SafeLoader):
    """Reads CloudFormation's short tags (!Ref, !Sub, !GetAtt) as plain data."""


def _tag(loader, suffix, node):
    if isinstance(node, yaml.ScalarNode):
        return {suffix: loader.construct_scalar(node)}
    if isinstance(node, yaml.SequenceNode):
        return {suffix: loader.construct_sequence(node)}
    return {suffix: loader.construct_mapping(node)}


_Loader.add_multi_constructor("!", _tag)
TEMPLATE = yaml.load(TEMPLATE_TEXT, Loader=_Loader)
RESOURCES = TEMPLATE["Resources"]


def render(value):
    """Resolve !Sub with the placeholders the policy templates use."""
    if isinstance(value, dict) and set(value) == {"Sub"}:
        return (value["Sub"].replace("${AWS::Partition}", "aws").replace("${AWS::Region}", contract.REGION)
                .replace("${AWS::AccountId}", ACCOUNT))
    if isinstance(value, dict):
        return {key: render(item) for key, item in value.items()}
    if isinstance(value, list):
        return [render(item) for item in value]
    return value


def as_list(value):
    return value if isinstance(value, list) else [value]


def properties(logical_id):
    return RESOURCES[logical_id]["Properties"]


def inline_statements(logical_id):
    (policy,) = properties(logical_id)["Policies"]
    return render(policy["PolicyDocument"]["Statement"])


def load_policy(path):
    if not path.is_file():
        pytest.skip(f"{path.name} is private and not in this checkout")
    return json.loads(path.read_text(encoding="utf-8"))["Statement"]


# --- Names, shape and tags -------------------------------------------------------


def test_the_template_creates_exactly_the_five_named_resources():
    built = {logical: item["Type"] for logical, item in RESOURCES.items()}
    assert built == {logical: kind for logical, kind in contract.STACK_RESOURCES.values()}
    assert properties("BackendFunction")["FunctionName"] == contract.FUNCTION_NAME
    assert properties("DraftsTable")["TableName"] == contract.TABLE_NAME
    assert properties("FunctionLogGroup")["LogGroupName"] == contract.LOG_GROUP_NAME
    assert properties("RuntimeRole")["RoleName"] == contract.RUNTIME_ROLE_NAME
    assert properties("InvokerRole")["RoleName"] == contract.INVOKER_ROLE_NAME


def test_nothing_public_hourly_or_account_specific_is_in_the_template():
    assert not re.search(r"\d{12}", TEMPLATE_TEXT), "no account number may be written into the template"
    assert properties("DraftsTable")["BillingMode"] == "PAY_PER_REQUEST"
    assert properties("FunctionLogGroup")["RetentionInDays"] == 1
    for forbidden in ("AWS::Lambda::Url", "AWS::Lambda::Permission", "AWS::ApiGateway", "AWS::S3::Bucket",
                      "ManagedPolicyArns", "AWS::IAM::ManagedPolicy", "AWS::IAM::User"):
        assert forbidden not in TEMPLATE_TEXT


@pytest.mark.parametrize("logical_id", sorted(RESOURCES))
def test_every_resource_carries_the_project_tag_and_the_run_id(logical_id):
    tags = {tag["Key"]: tag["Value"] for tag in properties(logical_id)["Tags"]}
    assert tags == {contract.PROJECT_TAG_KEY: contract.PROJECT_TAG_VALUE, contract.RUN_TAG_KEY: {"Ref": "RunId"}}


def test_the_run_id_pattern_accepts_what_the_deployment_generates():
    from ops.deploy import new_run_id

    pattern = TEMPLATE["Parameters"]["RunId"]["AllowedPattern"]
    assert re.fullmatch(pattern, new_run_id())
    assert TEMPLATE["Parameters"]["OfficeTokenDigests"]["NoEcho"] is True


def test_the_function_matches_the_handler_model_and_time_limit():
    function = properties("BackendFunction")
    assert function["Handler"] == "index.handler"
    assert function["Timeout"] == aws_settings.LAMBDA_TIMEOUT_SECONDS
    assert function["Role"] == {"GetAtt": "RuntimeRole.Arn"}
    variables = function["Environment"]["Variables"]
    assert variables == {
        "DRAFTS_TABLE": contract.TABLE_NAME,
        "BEDROCK_MODEL_ID": contract.MODEL_ID,
        "OFFICE_TOKEN_SHA256": {"Ref": "OfficeTokenDigests"},
    }
    assert RESOURCES["BackendFunction"]["DependsOn"] == "FunctionLogGroup"


# --- Roles ------------------------------------------------------------------------


@pytest.mark.parametrize("logical_id", ["RuntimeRole", "InvokerRole"])
def test_both_roles_carry_the_boundary_and_only_one_inline_policy(logical_id):
    role = properties(logical_id)
    assert role["PermissionsBoundary"] == {
        "Sub": "arn:${AWS::Partition}:iam::${AWS::AccountId}:policy/PriorAuthDeskRoleBoundary"}
    assert render(role["PermissionsBoundary"]) == contract.boundary_arn(ACCOUNT)
    assert len(role["Policies"]) == 1
    assert "ManagedPolicyArns" not in role


def test_the_runtime_role_is_trusted_by_lambda_only():
    (statement,) = properties("RuntimeRole")["AssumeRolePolicyDocument"]["Statement"]
    assert statement == {"Effect": "Allow", "Principal": {"Service": "lambda.amazonaws.com"},
                         "Action": "sts:AssumeRole"}


def test_the_invoker_role_is_trusted_by_the_one_developer_user_only():
    (statement,) = render(properties("InvokerRole")["AssumeRolePolicyDocument"]["Statement"])
    assert statement == {
        "Effect": "Allow",
        "Principal": {"AWS": f"arn:aws:iam::{ACCOUNT}:user/{contract.DEVELOPER_USER}"},
        "Action": "sts:AssumeRole",
    }
    assert ":root" not in json.dumps(properties("InvokerRole"))


def test_the_runtime_role_can_reach_only_its_table_its_log_streams_and_the_one_model():
    statements = {item["Sid"]: item for item in inline_statements("RuntimeRole")}
    assert set(statements) == {"DraftsOnly", "WriteFunctionLogs", "UseNovaProfile", "OnlyThroughUSProfile"}
    assert statements["DraftsOnly"]["Resource"] == contract.table_arn(ACCOUNT)
    assert sorted(statements["DraftsOnly"]["Action"]) == [
        "dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:Query", "dynamodb:UpdateItem"]
    assert statements["WriteFunctionLogs"]["Resource"] == contract.log_group_arn(ACCOUNT) + ":*"
    assert statements["UseNovaProfile"]["Resource"] == contract.inference_profile_arn(ACCOUNT)
    routed = statements["OnlyThroughUSProfile"]
    assert routed["Resource"] == contract.foundation_model_arns()
    assert routed["Condition"] == {
        "StringEquals": {"bedrock:InferenceProfileArn": contract.inference_profile_arn(ACCOUNT)}}
    every_action = [action for item in statements.values() for action in as_list(item["Action"])]
    assert not any("*" in action for action in every_action)
    assert "Scan" not in json.dumps(statements) and "DeleteItem" not in json.dumps(statements)


def test_the_invoker_role_can_only_invoke_the_one_function():
    (statement,) = inline_statements("InvokerRole")
    assert statement["Action"] == "lambda:InvokeFunction"
    assert statement["Resource"] == contract.function_arn(ACCOUNT)
    assert "Condition" not in statement


def test_the_store_only_uses_the_dynamodb_actions_the_runtime_role_holds():
    """Transactions need the permission of each write inside them, nothing more."""
    source = (ROOT / "referral_desk" / "store.py").read_text(encoding="utf-8")
    assert '"ConditionCheck"' not in source and '"Delete"' not in source
    assert "scan(" not in source and "batch_" not in source


# --- Against the private policy templates -------------------------------------------


def _covering(boundary, role_arn, statement):
    """Boundary statements that allow everything this inline statement allows."""
    matches = []
    for candidate in boundary:
        condition = json.loads(json.dumps(candidate.get("Condition", {})))
        principal = condition.get("ArnEquals", {}).pop("aws:PrincipalArn", None)
        if not condition.get("ArnEquals"):
            condition.pop("ArnEquals", None)
        if (
            principal == role_arn
            and set(as_list(statement["Action"])) <= set(as_list(candidate["Action"]))
            and set(as_list(statement["Resource"])) <= set(as_list(candidate["Resource"]))
            and condition == statement.get("Condition", {})
        ):
            matches.append(candidate["Sid"])
    return matches


def test_every_inline_permission_is_inside_the_boundary_and_the_boundary_has_nothing_spare():
    boundary = load_policy(BOUNDARY_FILE)
    used = set()
    for logical_id, role_name in (("RuntimeRole", contract.RUNTIME_ROLE_NAME),
                                  ("InvokerRole", contract.INVOKER_ROLE_NAME)):
        for statement in inline_statements(logical_id):
            matches = _covering(boundary, contract.role_arn(ACCOUNT, role_name), statement)
            assert matches, f"{logical_id} statement {statement.get('Sid')} is not allowed by the boundary"
            used.update(matches)
    assert used == {statement["Sid"] for statement in boundary}


def test_the_deployment_policy_names_the_same_resources_as_the_template():
    policy = {statement["Sid"]: statement for statement in load_policy(DEPLOY_FILE)}
    stack_arn = f"arn:aws:cloudformation:{contract.REGION}:{ACCOUNT}:stack/{contract.STACK_NAME}/*"
    roles = [contract.role_arn(ACCOUNT, contract.RUNTIME_ROLE_NAME),
             contract.role_arn(ACCOUNT, contract.INVOKER_ROLE_NAME)]
    log_group = contract.log_group_arn(ACCOUNT)

    assert policy["CreateDemo"]["Resource"] == stack_arn
    assert policy["CreateDemo"]["Condition"]["StringEquals"] == {
        f"aws:RequestTag/{contract.PROJECT_TAG_KEY}": contract.PROJECT_TAG_VALUE}
    assert policy["CreateDemo"]["Condition"]["Null"] == {"cloudformation:RoleArn": "true"}
    assert policy["RemoveDemo"]["Resource"] == stack_arn
    assert policy["RemoveDemo"]["Condition"]["StringEquals"] == {
        f"aws:ResourceTag/{contract.PROJECT_TAG_KEY}": contract.PROJECT_TAG_VALUE}
    assert policy["BoundedRoles"]["Resource"] == roles
    assert policy["BoundedRoles"]["Condition"]["ArnEquals"] == {
        "iam:PermissionsBoundary": contract.boundary_arn(ACCOUNT)}
    assert policy["RuntimeForLambda"]["Resource"] == roles[0]
    assert policy["RuntimeForLambda"]["Condition"] == {"StringEquals": {"iam:PassedToService": "lambda.amazonaws.com"}}
    assert policy["UseInvoker"]["Resource"] == roles[1]
    for sid in ("InspectFunction", "FunctionInStack", "UploadCode"):
        assert policy[sid]["Resource"] == contract.function_arn(ACCOUNT)
    assert policy["UploadCode"]["Condition"] == {
        "StringEquals": {f"aws:ResourceTag/{contract.PROJECT_TAG_KEY}": contract.PROJECT_TAG_VALUE}}
    for sid in ("InspectTable", "TableInStack"):
        assert policy[sid]["Resource"] == contract.table_arn(ACCOUNT)
    for sid in ("InspectLogTags", "LogsInStack"):
        assert policy[sid]["Resource"] == [log_group, log_group + ":*"]
    # Infrastructure can only be created or removed through CloudFormation.
    for sid in ("BoundedRoles", "TagRoles", "FunctionInStack", "TableInStack", "LogsInStack"):
        assert policy[sid]["Condition"]["StringEquals"]["aws:CalledViaFirst"] == "cloudformation.amazonaws.com"
