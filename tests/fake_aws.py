"""An in-memory stand-in for the handful of AWS calls the operator tooling makes.

It is deliberately strict:

- A call to any operation not written here fails the test. That is how the
  suite proves the tooling never lists an account's resources and never
  deletes a function, table, log group or role directly.
- Every call is recorded, so a test can assert exactly what was sent.
- Errors are injected per operation and raised as the real `ClientError`.

The account number is the documentation example, not a real account.
"""

import base64
import hashlib
import uuid

from botocore.exceptions import ClientError

from ops import contract
from ops.aws import Clients

ACCOUNT = "111122223333"
OTHER_ACCOUNT = "444455556666"
USER_ARN = f"arn:aws:iam::{ACCOUNT}:user/{contract.DEVELOPER_USER}"

# The IAM action each recorded call needs. Used to compare the tooling with
# the developer's deployment policy. STS GetCallerIdentity needs no permission.
IAM_ACTIONS = {
    ("sts", "get_caller_identity"): None,
    ("sts", "assume_role"): "sts:AssumeRole",
    ("cloudformation", "describe_stacks"): "cloudformation:DescribeStacks",
    ("cloudformation", "describe_stack_events"): "cloudformation:DescribeStackEvents",
    ("cloudformation", "describe_stack_resources"): "cloudformation:DescribeStackResources",
    ("cloudformation", "create_stack"): "cloudformation:CreateStack",
    ("cloudformation", "delete_stack"): "cloudformation:DeleteStack",
    ("lambda", "get_function_configuration"): "lambda:GetFunctionConfiguration",
    ("lambda", "list_tags"): "lambda:ListTags",
    ("lambda", "update_function_code"): "lambda:UpdateFunctionCode",
    ("dynamodb", "describe_table"): "dynamodb:DescribeTable",
    ("dynamodb", "list_tags_of_resource"): "dynamodb:ListTagsOfResource",
    ("logs", "describe_log_groups"): "logs:DescribeLogGroups",
    ("logs", "list_tags_for_resource"): "logs:ListTagsForResource",
    ("iam", "get_role"): "iam:GetRole",
    ("iam", "list_attached_role_policies"): "iam:ListAttachedRolePolicies",
    ("iam", "list_role_policies"): "iam:ListRolePolicies",
}
MUTATIONS = {("cloudformation", "create_stack"), ("cloudformation", "delete_stack"),
             ("lambda", "update_function_code")}


def client_error(code, message, operation="Operation"):
    return ClientError({"Error": {"Code": code, "Message": message}}, operation)


def access_denied(operation="Operation"):
    return client_error(
        "AccessDenied",
        f"User: {USER_ARN} is not authorized to perform this action on resource in account {ACCOUNT}",
        operation,
    )


class _Client:
    def __init__(self, cloud, service):
        self._cloud, self._service = cloud, service

    def __getattr__(self, operation):
        handler = getattr(self._cloud, f"_{self._service}_{operation}", None)
        if handler is None:
            raise AssertionError(f"The tooling called {self._service}.{operation}, which it must never use.")

        def call(**kwargs):
            self._cloud.calls.append((self._service, operation, kwargs))
            error = self._cloud.errors.get((self._service, operation))
            if callable(error):
                error = error(kwargs)
            if error is not None:
                raise error
            return handler(**kwargs)

        return call


class FakeCloud:
    def __init__(self, account=ACCOUNT):
        self.account = account
        self.identity_arn = f"arn:aws:iam::{account}:user/{contract.DEVELOPER_USER}"
        self.calls = []
        self.errors = {}
        self.stacks = {}  # stack ID -> stack
        self.functions, self.tables, self.log_groups, self.roles = {}, {}, {}, {}
        self.create_outcome = "CREATE_COMPLETE"
        self.delete_keeps = set()  # resource keys CloudFormation fails to delete
        self.resource_tag_override = None
        self.after_create = None  # optional hook to alter what was built
        self.decoy_log_groups = [contract.LOG_GROUP_NAME + "-older", contract.LOG_GROUP_NAME + "-test"]

    # --- helpers for tests ----------------------------------------------------

    def clients(self):
        return Clients(
            sts=_Client(self, "sts"), cloudformation=_Client(self, "cloudformation"),
            lambda_=_Client(self, "lambda"), dynamodb=_Client(self, "dynamodb"),
            logs=_Client(self, "logs"), iam=_Client(self, "iam"),
        )

    def fail(self, service, operation, error=None):
        self.errors[(service, operation)] = error or access_denied(operation)

    def heal(self, service, operation):
        self.errors.pop((service, operation), None)

    def made(self, service=None, operation=None):
        return [call for call in self.calls
                if (service is None or call[0] == service) and (operation is None or call[1] == operation)]

    def mutations(self):
        return [call for call in self.calls if call[:2] in MUTATIONS]

    def actions_used(self):
        return {IAM_ACTIONS[call[:2]] for call in self.calls} - {None}

    def live_stack(self):
        for stack in self.stacks.values():
            if stack["StackStatus"] != "DELETE_COMPLETE":
                return stack
        return None

    def add_resources(self, tags, keys=contract.RESOURCE_KEYS[1:]):
        """Create the five resources as CloudFormation would, with these tags."""
        for key in keys:
            name = contract.RESOURCE_NAMES[key]
            if key == "function":
                self.functions[name] = {
                    "FunctionName": name, "FunctionArn": contract.function_arn(self.account),
                    "Role": contract.role_arn(self.account, contract.RUNTIME_ROLE_NAME),
                    "State": "Active", "LastUpdateStatus": "Successful", "CodeSha256": "placeholder",
                    "Timeout": 30, "Tags": dict(tags),
                }
            elif key == "table":
                self.tables[name] = {
                    "TableName": name, "TableArn": contract.table_arn(self.account),
                    "TableId": str(uuid.uuid4()), "TableStatus": "ACTIVE", "Tags": dict(tags),
                }
            elif key == "log_group":
                arn = contract.log_group_arn(self.account)
                self.log_groups[name] = {
                    "logGroupName": name, "arn": arn + ":*", "logGroupArn": arn,
                    "creationTime": 1798600000000 + len(self.calls), "retentionInDays": 1, "Tags": dict(tags),
                }
            else:
                self.roles[name] = {
                    "RoleName": name, "RoleId": "AROA" + uuid.uuid4().hex[:16].upper(),
                    "Arn": contract.role_arn(self.account, name),
                    "PermissionsBoundary": {"PermissionsBoundaryType": "Policy",
                                            "PermissionsBoundaryArn": contract.boundary_arn(self.account)},
                    "Tags": [{"Key": k, "Value": v} for k, v in tags.items()],
                    "Attached": [], "Inline": ["only-policy"],
                }

    def _store_for(self, key):
        return {"function": self.functions, "table": self.tables, "log_group": self.log_groups,
                "runtime_role": self.roles, "invoker_role": self.roles}[key]

    # --- STS --------------------------------------------------------------------

    def _sts_get_caller_identity(self):
        return {"Account": self.account, "Arn": self.identity_arn, "UserId": "AIDAEXAMPLEEXAMPLE"}

    def _sts_assume_role(self, RoleArn, RoleSessionName, DurationSeconds):
        return {"Credentials": {"AccessKeyId": "ASIAINVOKERONLY", "SecretAccessKey": "invoker-secret",
                                "SessionToken": "invoker-session-token"}}

    # --- CloudFormation -----------------------------------------------------------

    def _find_stack(self, reference):
        if reference.startswith("arn:"):
            return self.stacks.get(reference)
        stack = self.live_stack()
        return stack if stack is not None and stack["StackName"] == reference else None

    def _cloudformation_describe_stacks(self, StackName):
        stack = self._find_stack(StackName)
        if stack is None:
            raise client_error("ValidationError", f"Stack with id {StackName} does not exist", "DescribeStacks")
        if stack["StackStatus"] in stack["_then"]:
            # In-progress statuses advance by one step each time they are read.
            shown = dict(stack)
            stack["StackStatus"] = stack["_then"][stack["StackStatus"]]
            return {"Stacks": [{k: v for k, v in shown.items() if not k.startswith("_")}]}
        return {"Stacks": [{k: v for k, v in stack.items() if not k.startswith("_")}]}

    def _cloudformation_create_stack(self, **kwargs):
        if self.live_stack() is not None:
            raise client_error("AlreadyExistsException", "Stack already exists", "CreateStack")
        stack_id = f"arn:aws:cloudformation:{contract.REGION}:{self.account}:stack/{kwargs['StackName']}/{uuid.uuid4()}"
        tags = {tag["Key"]: tag["Value"] for tag in kwargs.get("Tags", [])}
        succeeded = self.create_outcome == "CREATE_COMPLETE"
        self.stacks[stack_id] = {
            "StackId": stack_id, "StackName": kwargs["StackName"], "Tags": kwargs.get("Tags", []),
            "StackStatus": "CREATE_IN_PROGRESS",
            "_then": {"CREATE_IN_PROGRESS": self.create_outcome if succeeded else "ROLLBACK_IN_PROGRESS",
                      "ROLLBACK_IN_PROGRESS": self.create_outcome},
            "_events": [] if succeeded else [{
                "LogicalResourceId": "BackendFunction", "ResourceStatus": "CREATE_FAILED",
                "ResourceStatusReason": f"User: {USER_ARN} is not authorized to perform: lambda:Example",
            }],
            # What CloudFormation reports for each resource. It records what the stack
            # did, not what exists now: a change made outside the stack does not alter
            # it. After a rollback every row reads DELETE_COMPLETE, and the resource
            # whose creation failed never received a physical ID.
            "_rows": [{
                "LogicalResourceId": logical, "ResourceType": kind,
                "PhysicalResourceId": "" if not succeeded and key == "function" else contract.RESOURCE_NAMES[key],
                "ResourceStatus": "CREATE_COMPLETE" if succeeded else "DELETE_COMPLETE",
            } for key, (logical, kind) in contract.STACK_RESOURCES.items()],
        }
        if succeeded:
            self.add_resources(self.resource_tag_override or tags)
            if self.after_create:
                self.after_create(self)
        return {"StackId": stack_id}

    def _cloudformation_describe_stack_resources(self, StackName):
        stack = self._find_stack(StackName)
        assert stack is not None
        return {"StackResources": [dict(row) for row in stack["_rows"]]}

    def _cloudformation_describe_stack_events(self, StackName):
        return {"StackEvents": self._find_stack(StackName)["_events"]}

    def _cloudformation_delete_stack(self, StackName, ClientRequestToken):
        stack = self._find_stack(StackName)
        assert stack is not None, "delete_stack was called for a stack that does not exist"
        for key in contract.RESOURCE_KEYS[1:]:
            if key not in self.delete_keeps:
                self._store_for(key).pop(contract.RESOURCE_NAMES[key], None)
        kept = {contract.STACK_RESOURCES[key][0] for key in self.delete_keeps}
        for row in stack["_rows"]:
            if row["ResourceStatus"] != "DELETE_COMPLETE":
                row["ResourceStatus"] = "DELETE_FAILED" if row["LogicalResourceId"] in kept else "DELETE_COMPLETE"
        failed = bool(self.delete_keeps)
        stack["StackStatus"] = "DELETE_IN_PROGRESS"
        stack["_then"] = {"DELETE_IN_PROGRESS": "DELETE_FAILED" if failed else "DELETE_COMPLETE"}
        stack["_events"] = [{
            "LogicalResourceId": contract.STACK_RESOURCES[key][0], "ResourceStatus": "DELETE_FAILED",
            "ResourceStatusReason": f"Resource in account {self.account} could not be deleted",
        } for key in sorted(self.delete_keeps)]
        return {}

    # --- Lambda -------------------------------------------------------------------

    def _lambda_get_function_configuration(self, FunctionName):
        function = self.functions.get(FunctionName)
        if function is None:
            raise client_error("ResourceNotFoundException", "Function not found", "GetFunctionConfiguration")
        return {k: v for k, v in function.items() if k != "Tags"}

    def _lambda_list_tags(self, Resource):
        for function in self.functions.values():
            if function["FunctionArn"] == Resource:
                return {"Tags": dict(function["Tags"])}
        raise client_error("ResourceNotFoundException", "Function not found", "ListTags")

    def _lambda_update_function_code(self, FunctionName, ZipFile):
        function = self.functions[FunctionName]
        function["CodeSha256"] = base64.b64encode(hashlib.sha256(ZipFile).digest()).decode("ascii")
        return {k: v for k, v in function.items() if k != "Tags"}

    # --- DynamoDB -----------------------------------------------------------------

    def _dynamodb_describe_table(self, TableName):
        table = self.tables.get(TableName)
        if table is None:
            raise client_error("ResourceNotFoundException", "Requested resource not found", "DescribeTable")
        return {"Table": {k: v for k, v in table.items() if k != "Tags"}}

    def _dynamodb_list_tags_of_resource(self, ResourceArn):
        for table in self.tables.values():
            if table["TableArn"] == ResourceArn:
                return {"Tags": [{"Key": k, "Value": v} for k, v in table["Tags"].items()]}
        raise client_error("ResourceNotFoundException", "Requested resource not found", "ListTagsOfResource")

    # --- CloudWatch Logs: one group per page, to exercise paging --------------------

    def _logs_describe_log_groups(self, logGroupNamePrefix, nextToken=None):
        # Decoys first, so the exact name is always on the last page.
        names = [name for name in [*self.decoy_log_groups, *self.log_groups]
                 if name.startswith(logGroupNamePrefix)]
        index = int(nextToken or 0)
        page = {"logGroups": []}
        if index < len(names):
            name = names[index]
            group = self.log_groups.get(name) or {"logGroupName": name, "arn": "arn:decoy:*", "creationTime": 1}
            page["logGroups"] = [{k: v for k, v in group.items() if k != "Tags"}]
        if index + 1 < len(names):
            page["nextToken"] = str(index + 1)
        return page

    def _logs_list_tags_for_resource(self, resourceArn):
        for group in self.log_groups.values():
            if group["logGroupArn"] == resourceArn:
                return {"tags": dict(group["Tags"])}
        raise client_error("ResourceNotFoundException", "Log group not found", "ListTagsForResource")

    # --- IAM ----------------------------------------------------------------------

    def _iam_get_role(self, RoleName):
        role = self.roles.get(RoleName)
        if role is None:
            raise client_error("NoSuchEntity", f"The role with name {RoleName} cannot be found.", "GetRole")
        return {"Role": {k: v for k, v in role.items() if k not in ("Attached", "Inline")}}

    def _iam_list_attached_role_policies(self, RoleName):
        return {"AttachedPolicies": list(self.roles[RoleName]["Attached"])}

    def _iam_list_role_policies(self, RoleName):
        return {"PolicyNames": list(self.roles[RoleName]["Inline"])}
