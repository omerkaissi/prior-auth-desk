"""Read-only checks of the six exact names.

Each check answers one of three things and never guesses:

- `absent`   AWS said, in so many words, that this exact name does not exist.
- `present`  AWS returned this exact name, with its identifiers and tags.
- `unknown`  anything else, including access denied, a timeout or an odd reply.

Only a service's specific "not found" error counts as absent. An empty or
failed answer is unknown. No list call is used except for log groups, where
no lookup by exact name exists: there the exact name is used as the prefix
and every page is read and compared for equality.
"""

from dataclasses import dataclass, field

from botocore.exceptions import BotoCoreError, ClientError

from ops import contract
from ops.aws import error_is, failure_text

ABSENT, PRESENT, UNKNOWN = "absent", "present", "unknown"
MAX_LOG_GROUP_PAGES = 50
_AWS_ERRORS = (ClientError, BotoCoreError)


@dataclass
class Found:
    key: str
    state: str
    ids: dict = field(default_factory=dict)
    tags: dict | None = None  # None when the tags could not be read
    reason: str = ""

    @property
    def name(self):
        return contract.RESOURCE_NAMES[self.key]


def _unknown(key, reason):
    return Found(key, UNKNOWN, reason=reason if isinstance(reason, str) else failure_text(reason))


def _tag_dict(pairs, key_name="Key", value_name="Value"):
    return {pair[key_name]: pair[value_name] for pair in pairs or []}


def probe_stack(cloudformation, reference=contract.STACK_NAME):
    """Look up the stack by exact name, or by its full stack ID."""
    try:
        stacks = cloudformation.describe_stacks(StackName=reference).get("Stacks", [])
    except _AWS_ERRORS as error:
        if error_is(error, "ValidationError", "does not exist"):
            return Found("stack", ABSENT)
        return _unknown("stack", error)
    if len(stacks) != 1 or stacks[0].get("StackName") != contract.STACK_NAME:
        return _unknown("stack", "CloudFormation answered with something other than this one stack.")
    stack = stacks[0]
    if reference != contract.STACK_NAME and stack.get("StackId") != reference:
        return _unknown("stack", "CloudFormation answered with a different stack ID.")
    ids = {
        "stack_id": stack.get("StackId"),
        "status": stack.get("StackStatus"),
        "status_reason": stack.get("StackStatusReason"),
    }
    return Found("stack", PRESENT, ids=ids, tags=_tag_dict(stack.get("Tags")))


def probe_function(lambda_client):
    try:
        config = lambda_client.get_function_configuration(FunctionName=contract.FUNCTION_NAME)
    except _AWS_ERRORS as error:
        if error_is(error, "ResourceNotFoundException"):
            return Found("function", ABSENT)
        return _unknown("function", error)
    if config.get("FunctionName") != contract.FUNCTION_NAME or not config.get("FunctionArn"):
        return _unknown("function", "Lambda answered with a different function.")
    found = Found("function", PRESENT, ids={
        "arn": config["FunctionArn"],
        "role_arn": config.get("Role"),
        "state": config.get("State"),
        "last_update_status": config.get("LastUpdateStatus"),
        "code_sha256": config.get("CodeSha256"),
        "timeout": config.get("Timeout"),
    })
    try:
        found.tags = dict(lambda_client.list_tags(Resource=config["FunctionArn"]).get("Tags") or {})
    except _AWS_ERRORS as error:
        found.reason = f"tags not readable ({failure_text(error)})"
    return found


def probe_table(dynamodb):
    try:
        table = dynamodb.describe_table(TableName=contract.TABLE_NAME)["Table"]
    except _AWS_ERRORS as error:
        if error_is(error, "ResourceNotFoundException"):
            return Found("table", ABSENT)
        return _unknown("table", error)
    if table.get("TableName") != contract.TABLE_NAME or not table.get("TableArn"):
        return _unknown("table", "DynamoDB answered with a different table.")
    found = Found("table", PRESENT, ids={
        "arn": table["TableArn"],
        "table_id": table.get("TableId"),
        "status": table.get("TableStatus"),
    })
    try:
        found.tags = _tag_dict(dynamodb.list_tags_of_resource(ResourceArn=table["TableArn"]).get("Tags"))
    except _AWS_ERRORS as error:
        found.reason = f"tags not readable ({failure_text(error)})"
    return found


def probe_log_group(logs):
    matches, token, pages = [], None, 0
    while True:
        request = {"logGroupNamePrefix": contract.LOG_GROUP_NAME}
        if token:
            request["nextToken"] = token
        try:
            page = logs.describe_log_groups(**request)
        except _AWS_ERRORS as error:
            # A failed page never means "no such log group".
            return _unknown("log_group", error)
        if not isinstance(page, dict) or not isinstance(page.get("logGroups"), list):
            return _unknown("log_group", "Missing or malformed log group list.")
        for group in page["logGroups"]:
            if not isinstance(group, dict) or not isinstance(group.get("logGroupName"), str):
                return _unknown("log_group", "Missing or malformed log group name.")
            if group["logGroupName"] == contract.LOG_GROUP_NAME:
                matches.append(group)
        token = page.get("nextToken")
        if "nextToken" in page and (not isinstance(token, str) or not token):
            return _unknown("log_group", "Invalid pagination token.")
        pages += 1
        if not token:
            break
        if pages >= MAX_LOG_GROUP_PAGES:
            return _unknown("log_group", "Too many log groups share this prefix to read them all.")
    if not matches:
        return Found("log_group", ABSENT)
    if len(matches) > 1:
        return _unknown("log_group", "CloudWatch Logs returned this name more than once.")
    group = matches[0]
    arn = group.get("logGroupArn") or str(group.get("arn", "")).removesuffix(":*")
    if not arn:
        return _unknown("log_group", "CloudWatch Logs returned no ARN for this log group.")
    found = Found("log_group", PRESENT, ids={
        "arn": arn,
        "creation_time": group.get("creationTime"),
        "retention_days": group.get("retentionInDays"),
    })
    try:
        found.tags = dict(logs.list_tags_for_resource(resourceArn=arn).get("tags") or {})
    except _AWS_ERRORS as error:
        found.reason = f"tags not readable ({failure_text(error)})"
    return found


def probe_role(iam, key):
    name = contract.RESOURCE_NAMES[key]
    try:
        role = iam.get_role(RoleName=name)["Role"]
    except _AWS_ERRORS as error:
        if error_is(error, "NoSuchEntity"):
            return Found(key, ABSENT)
        return _unknown(key, error)
    if role.get("RoleName") != name or not role.get("RoleId"):
        return _unknown(key, "IAM answered with a different role.")
    ids = {
        "arn": role.get("Arn"),
        "role_id": role["RoleId"],
        "boundary_arn": (role.get("PermissionsBoundary") or {}).get("PermissionsBoundaryArn"),
    }
    return Found(key, PRESENT, ids=ids, tags=_tag_dict(role.get("Tags")))


def probe_all(clients, stack_reference=contract.STACK_NAME):
    """Check all six names. Returns `{key: Found}` in a fixed order."""
    return {
        "stack": probe_stack(clients.cloudformation, stack_reference),
        "function": probe_function(clients.lambda_),
        "table": probe_table(clients.dynamodb),
        "log_group": probe_log_group(clients.logs),
        "runtime_role": probe_role(clients.iam, "runtime_role"),
        "invoker_role": probe_role(clients.iam, "invoker_role"),
    }


def carries_run_tags(found, run_id):
    """True only when the tags were read and name this project and this run."""
    tags = found.tags
    return (
        tags is not None
        and tags.get(contract.PROJECT_TAG_KEY) == contract.PROJECT_TAG_VALUE
        and tags.get(contract.RUN_TAG_KEY) == run_id
    )
