"""The deployment contract: every fixed name this demo may touch in AWS.

Nothing here is configurable from the environment. The developer's IAM
policies name these exact resources, so a different stack name, region or
profile is refused instead of being tried.

No account number appears in this file. Account-specific values are resolved
at run time from the signed-in session and kept in ignored, private files.
"""

import re

PROFILE = "referral-desk-dev"
REGION = "us-east-1"
PARTITION = "aws"
DEVELOPER_USER = "referral-desk-dev"

STACK_NAME = "prior-auth-desk-demo"
FUNCTION_NAME = "prior-auth-desk-demo-backend"
TABLE_NAME = "prior-auth-desk-demo-drafts"
LOG_GROUP_NAME = "/aws/lambda/prior-auth-desk-demo-backend"
RUNTIME_ROLE_NAME = "prior-auth-desk-demo-runtime"
INVOKER_ROLE_NAME = "prior-auth-desk-demo-invoker"
BOUNDARY_POLICY_NAME = "PriorAuthDeskRoleBoundary"

# The six names that must be free before a deployment and gone after a teardown.
RESOURCE_KEYS = ("stack", "function", "table", "log_group", "runtime_role", "invoker_role")
RESOURCE_NAMES = {
    "stack": STACK_NAME,
    "function": FUNCTION_NAME,
    "table": TABLE_NAME,
    "log_group": LOG_GROUP_NAME,
    "runtime_role": RUNTIME_ROLE_NAME,
    "invoker_role": INVOKER_ROLE_NAME,
}
# Logical ID and type of each stack resource, as written in infra/template.yaml.
STACK_RESOURCES = {
    "function": ("BackendFunction", "AWS::Lambda::Function"),
    "table": ("DraftsTable", "AWS::DynamoDB::Table"),
    "log_group": ("FunctionLogGroup", "AWS::Logs::LogGroup"),
    "runtime_role": ("RuntimeRole", "AWS::IAM::Role"),
    "invoker_role": ("InvokerRole", "AWS::IAM::Role"),
}

PROJECT_TAG_KEY = "project"
PROJECT_TAG_VALUE = "prior-auth-desk"
RUN_TAG_KEY = "run-id"

# The one approved model: a US cross-region inference profile and the three
# foundation-model destinations it may route to.
MODEL_ID = "us.amazon.nova-2-lite-v1:0"
FOUNDATION_MODEL_ID = "amazon.nova-2-lite-v1:0"
MODEL_DESTINATION_REGIONS = ("us-east-1", "us-east-2", "us-west-2")

# Standard on-demand rates in USD for the profile's source region, us-east-1,
# as read from the AWS Price List API on 2026-12-29. Used for estimates only.
PRICE_USD_PER_1K_INPUT_TOKENS = 0.00033
PRICE_USD_PER_1K_OUTPUT_TOKENS = 0.00275
PRICE_SOURCE = (
    "AWS Price List API, us-east-1 standard on-demand rates in USD, read on 2026-12-29: "
    "$0.00033 per 1,000 input tokens and $0.00275 per 1,000 output tokens"
)

# Upper bound on model call attempts for one deployed run. Enforced on the
# laptop, where every live request passes. An attempt counts even if it fails.
MODEL_CALL_LIMIT = 40

CAPABILITIES = ("CAPABILITY_NAMED_IAM",)
STACK_CREATE_TIMEOUT_MINUTES = 10

_USER_ARN = re.compile(rf"arn:{PARTITION}:iam::(\d{{12}}):user/{re.escape(DEVELOPER_USER)}")
_ACCOUNT_NUMBER = re.compile(r"(?<!\d)\d{12}(?!\d)")


def account_from_developer_arn(arn):
    """Return the account number if `arn` is exactly the developer's IAM user, else None."""
    match = _USER_ARN.fullmatch(arn) if isinstance(arn, str) else None
    return match.group(1) if match else None


def mask(text):
    """Remove account numbers from anything that will be printed or saved as evidence."""
    return _ACCOUNT_NUMBER.sub("<account>", str(text))


def tags_for(run_id):
    return {PROJECT_TAG_KEY: PROJECT_TAG_VALUE, RUN_TAG_KEY: run_id}


def role_arn(account, role_name):
    return f"arn:{PARTITION}:iam::{account}:role/{role_name}"


def function_arn(account):
    return f"arn:{PARTITION}:lambda:{REGION}:{account}:function:{FUNCTION_NAME}"


def table_arn(account):
    return f"arn:{PARTITION}:dynamodb:{REGION}:{account}:table/{TABLE_NAME}"


def log_group_arn(account):
    return f"arn:{PARTITION}:logs:{REGION}:{account}:log-group:{LOG_GROUP_NAME}"


def boundary_arn(account):
    return f"arn:{PARTITION}:iam::{account}:policy/{BOUNDARY_POLICY_NAME}"


def inference_profile_arn(account):
    return f"arn:{PARTITION}:bedrock:{REGION}:{account}:inference-profile/{MODEL_ID}"


def foundation_model_arns():
    return [
        f"arn:{PARTITION}:bedrock:{region}::foundation-model/{FOUNDATION_MODEL_ID}"
        for region in MODEL_DESTINATION_REGIONS
    ]
