"""Open the one permitted AWS session and prove who it is before anything else.

Every check fails closed: a missing setting, a wrong profile, a root user, a
long-lived access key or an identity that cannot be confirmed stops the
command before it reads or changes anything.

The expected identity is not typed in by anyone. `aws login` records the
signed-in IAM user in the profile, and the live answer from STS must equal it.
Account numbers stay inside the process and the ignored inventory file.
"""

import os
from dataclasses import dataclass

from ops import contract
from referral_desk import aws_settings

# Settings that would make a profile something other than a console login.
_FOREIGN_PROFILE_KEYS = (
    "aws_access_key_id", "aws_secret_access_key", "aws_session_token",
    "role_arn", "source_profile", "credential_source", "credential_process",
    "web_identity_token_file", "sso_session", "sso_start_url",
)
_KEY_VARIABLES = ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN")


class OpsError(Exception):
    """A safety check failed. The caller stops; nothing further is attempted."""


@dataclass(frozen=True)
class Identity:
    account: str
    arn: str


@dataclass
class Clients:
    sts: object
    cloudformation: object
    lambda_: object
    dynamodb: object
    logs: object
    iam: object


def failure_text(error):
    """One short, masked line describing an AWS or network error."""
    details = getattr(error, "response", None) or {}
    code = details.get("Error", {}).get("Code") or type(error).__name__
    message = details.get("Error", {}).get("Message") or str(error)
    return contract.mask(f"{code}: {' '.join(message.split())}")[:220]


def error_is(error, code, fragment=None):
    """True only for a service error with exactly this code (and message fragment)."""
    details = (getattr(error, "response", None) or {}).get("Error", {})
    return details.get("Code") == code and (fragment is None or fragment in details.get("Message", ""))


def require_environment(environ):
    """The command line must name the profile and region explicitly."""
    if environ.get("AWS_PROFILE") != contract.PROFILE:
        raise OpsError(f"Set AWS_PROFILE={contract.PROFILE} on the command line. Nothing was attempted.")
    if environ.get("AWS_REGION") != contract.REGION:
        raise OpsError(f"Set AWS_REGION={contract.REGION} on the command line. Nothing was attempted.")
    if environ.get("AWS_DEFAULT_REGION") not in (None, "", contract.REGION):
        raise OpsError(f"AWS_DEFAULT_REGION points away from {contract.REGION}. Unset it. Nothing was attempted.")
    present = [name for name in _KEY_VARIABLES if environ.get(name)]
    if present:
        raise OpsError(
            f"Access key variables are set in the environment ({', '.join(present)}). "
            "This project uses the console-login profile only. Unset them. Nothing was attempted."
        )


def check_profile(profile_config):
    """Return the IAM user ARN the profile was signed in as, or refuse."""
    foreign = [key for key in _FOREIGN_PROFILE_KEYS if key in profile_config]
    if foreign:
        raise OpsError(
            f"Profile {contract.PROFILE} has settings a console-login profile should not have "
            f"({', '.join(foreign)}). Nothing was attempted."
        )
    if profile_config.get("region") not in (None, contract.REGION):
        raise OpsError(f"Profile {contract.PROFILE} is set to another region. Nothing was attempted.")
    expected_arn = profile_config.get("login_session")
    if contract.account_from_developer_arn(expected_arn) is None:
        raise OpsError(
            f"Profile {contract.PROFILE} is not signed in as the IAM user {contract.DEVELOPER_USER}. "
            f"In your own terminal run: aws login --profile {contract.PROFILE}"
        )
    return expected_arn


def open_session(environ=None):
    """Return `(boto3 session, expected IAM user ARN)` for the developer profile."""
    environ = os.environ if environ is None else environ
    require_environment(environ)

    import boto3
    import botocore.session
    from botocore.exceptions import BotoCoreError

    try:
        core = botocore.session.Session(profile=contract.PROFILE)
        expected_arn = check_profile(core.get_scoped_config())
        # A named profile makes the SDK ignore access keys in the environment.
        session = boto3.Session(botocore_session=core, region_name=contract.REGION)
        credentials = session.get_credentials()
    except BotoCoreError as error:
        raise OpsError(f"Could not load profile {contract.PROFILE} ({failure_text(error)}).") from error
    if credentials is None or credentials.method != "login":
        raise OpsError(
            f"Profile {contract.PROFILE} did not resolve to console-login credentials. "
            f"In your own terminal run: aws login --profile {contract.PROFILE}"
        )
    return session, expected_arn


def verify_identity(sts_client, expected_arn):
    """Ask STS who is signed in. Must be exactly the developer's IAM user."""
    from botocore.exceptions import BotoCoreError, ClientError

    try:
        answer = sts_client.get_caller_identity()
    except (ClientError, BotoCoreError) as error:
        raise OpsError(
            f"Could not confirm the signed-in identity ({failure_text(error)}). "
            f"In your own terminal run: aws login --profile {contract.PROFILE}"
        ) from error
    arn, account = answer.get("Arn", ""), answer.get("Account", "")
    if arn.endswith(":root"):
        raise OpsError("Signed in as the root user. Stop and use the developer profile. Nothing was attempted.")
    if not account or contract.account_from_developer_arn(arn) != account:
        raise OpsError(f"The signed-in identity is not the IAM user {contract.DEVELOPER_USER}. Nothing was attempted.")
    if arn != expected_arn:
        raise OpsError("The signed-in identity is not the one recorded in the profile. Nothing was attempted.")
    return Identity(account=account, arn=arn)


def clients_for(session):
    config = aws_settings.control_config()
    return Clients(
        sts=session.client("sts", config=config),
        cloudformation=session.client("cloudformation", config=config),
        lambda_=session.client("lambda", config=config),
        dynamodb=session.client("dynamodb", config=config),
        logs=session.client("logs", config=config),
        iam=session.client("iam", config=config),
    )
