"""Timeouts and retry limits for every AWS client this project creates.

They live in one place because they depend on each other:

    Bedrock worst case + one DynamoDB worst case  <  Lambda timeout  <  Invoke read timeout

- The laptop waits longer than the function may run, so it never gives up on a
  request that is still creating a draft.
- Invoke and the model call are attempted exactly once. The SDK setting
  `max_attempts=1` means one *retry* (two requests), so `total_max_attempts`
  is used instead. A second Invoke could create a second draft, and a second
  model call would be billed.
- DynamoDB may try twice. Its transactional writes carry an idempotency token
  that the SDK fills in, so a repeat cannot apply the same change twice.

`tests/test_aws_settings.py` checks the numbers the SDK actually resolves and
compares the Lambda timeout with `infra/template.yaml`.
"""

LAMBDA_TIMEOUT_SECONDS = 30

INVOKE_CONNECT_TIMEOUT = 5
INVOKE_READ_TIMEOUT = 40
INVOKE_TOTAL_ATTEMPTS = 1

BEDROCK_CONNECT_TIMEOUT = 2
BEDROCK_READ_TIMEOUT = 15
BEDROCK_TOTAL_ATTEMPTS = 1

DYNAMODB_CONNECT_TIMEOUT = 2
DYNAMODB_READ_TIMEOUT = 3
DYNAMODB_TOTAL_ATTEMPTS = 2
# Longest pause the SDK's standard mode can add before a second attempt.
DYNAMODB_MAX_BACKOFF = 1

CONTROL_CONNECT_TIMEOUT = 5
CONTROL_READ_TIMEOUT = 20
CONTROL_TOTAL_ATTEMPTS = 3


def bedrock_worst_case_seconds():
    return BEDROCK_TOTAL_ATTEMPTS * (BEDROCK_CONNECT_TIMEOUT + BEDROCK_READ_TIMEOUT)


def dynamodb_worst_case_seconds():
    """One DynamoDB call that fails slowly and is tried again."""
    attempts = DYNAMODB_TOTAL_ATTEMPTS
    return attempts * (DYNAMODB_CONNECT_TIMEOUT + DYNAMODB_READ_TIMEOUT) + (attempts - 1) * DYNAMODB_MAX_BACKOFF


def _config(connect, read, attempts):
    # Imported here so offline code paths never need botocore.
    from botocore.config import Config

    return Config(
        connect_timeout=connect,
        read_timeout=read,
        retries={"total_max_attempts": attempts, "mode": "standard"},
    )


def invoke_config():
    """Laptop to Lambda. One request, no retry."""
    return _config(INVOKE_CONNECT_TIMEOUT, INVOKE_READ_TIMEOUT, INVOKE_TOTAL_ATTEMPTS)


def bedrock_config():
    """Lambda to Bedrock. One request, no retry."""
    return _config(BEDROCK_CONNECT_TIMEOUT, BEDROCK_READ_TIMEOUT, BEDROCK_TOTAL_ATTEMPTS)


def dynamodb_config():
    """Lambda to DynamoDB."""
    return _config(DYNAMODB_CONNECT_TIMEOUT, DYNAMODB_READ_TIMEOUT, DYNAMODB_TOTAL_ATTEMPTS)


def control_config():
    """Deployment and verification calls. Reads may retry; writes carry request tokens."""
    return _config(CONTROL_CONNECT_TIMEOUT, CONTROL_READ_TIMEOUT, CONTROL_TOTAL_ATTEMPTS)
