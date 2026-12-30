"""Who may call AWS, how often, and what a run may be called afterwards.

Covers the identity guard, the retry and timeout limits the SDK actually
resolves, the single shared path to the deployed function, the model call
limit and the rule for labelling evidence as live. All offline.
"""

import importlib.util
import io
import json
from pathlib import Path

import boto3
import pytest

from fake_aws import ACCOUNT, OTHER_ACCOUNT, USER_ARN, FakeCloud, access_denied
from ops import contract, evidence, inventory
from ops.aws import Identity, OpsError, check_profile, require_environment, verify_identity
from ops.live import BudgetedBackend, CallLedger, build_live_backend, reaches_the_model
from referral_desk import aws_settings, lambda_handler, server
from referral_desk.backends import BackendError, LambdaBackend

ROOT = Path(__file__).resolve().parents[1]
GOOD_ENVIRONMENT = {"AWS_PROFILE": "referral-desk-dev", "AWS_REGION": "us-east-1"}


# --- Environment and profile: fail closed ------------------------------------------


@pytest.mark.parametrize("environ, complaint", [
    ({}, "AWS_PROFILE"),
    ({"AWS_PROFILE": "default", "AWS_REGION": "us-east-1"}, "AWS_PROFILE"),
    ({"AWS_PROFILE": "referral-desk-dev"}, "AWS_REGION"),
    ({"AWS_PROFILE": "referral-desk-dev", "AWS_REGION": "us-west-2"}, "AWS_REGION"),
    ({**GOOD_ENVIRONMENT, "AWS_DEFAULT_REGION": "eu-west-1"}, "AWS_DEFAULT_REGION"),
    ({**GOOD_ENVIRONMENT, "AWS_ACCESS_KEY_ID": "AKIAEXAMPLE"}, "Access key variables"),
    ({**GOOD_ENVIRONMENT, "AWS_SESSION_TOKEN": "x"}, "Access key variables"),
])
def test_the_command_line_must_name_the_one_profile_and_region_and_carry_no_keys(environ, complaint):
    with pytest.raises(OpsError, match=complaint):
        require_environment(environ)


def test_the_expected_environment_is_accepted():
    require_environment(GOOD_ENVIRONMENT)
    require_environment({**GOOD_ENVIRONMENT, "AWS_DEFAULT_REGION": "us-east-1"})


@pytest.mark.parametrize("profile", [
    {},
    {"login_session": f"arn:aws:iam::{ACCOUNT}:root"},
    {"login_session": f"arn:aws:iam::{ACCOUNT}:user/someone-else"},
    {"login_session": f"arn:aws:sts::{ACCOUNT}:assumed-role/Admin/session"},
    {"login_session": USER_ARN, "region": "eu-west-1"},
    {"login_session": USER_ARN, "aws_access_key_id": "AKIAEXAMPLE"},
    {"login_session": USER_ARN, "role_arn": f"arn:aws:iam::{ACCOUNT}:role/Admin"},
    {"login_session": USER_ARN, "credential_process": "/usr/local/bin/anything"},
])
def test_only_a_console_login_profile_for_the_developer_user_is_accepted(profile):
    with pytest.raises(OpsError):
        check_profile(profile)


def test_a_console_login_profile_yields_the_expected_user():
    assert check_profile({"login_session": USER_ARN, "region": "us-east-1"}) == USER_ARN


@pytest.mark.parametrize("arn, account", [
    (f"arn:aws:iam::{ACCOUNT}:root", ACCOUNT),
    (f"arn:aws:iam::{ACCOUNT}:user/someone-else", ACCOUNT),
    (f"arn:aws:sts::{ACCOUNT}:assumed-role/Admin/session", ACCOUNT),
    (f"arn:aws:iam::{OTHER_ACCOUNT}:user/referral-desk-dev", OTHER_ACCOUNT),  # right name, other account
    (USER_ARN, OTHER_ACCOUNT),  # the ARN and the account disagree
])
def test_any_identity_other_than_the_recorded_developer_user_is_refused(arn, account):
    cloud = FakeCloud(account=account)
    cloud.identity_arn = arn
    with pytest.raises(OpsError) as refusal:
        verify_identity(cloud.clients().sts, USER_ARN)
    assert ACCOUNT not in str(refusal.value) and OTHER_ACCOUNT not in str(refusal.value)


def test_an_identity_that_cannot_be_confirmed_is_refused_without_leaking_the_account():
    cloud = FakeCloud()
    cloud.fail("sts", "get_caller_identity")
    with pytest.raises(OpsError, match="Could not confirm") as refusal:
        verify_identity(cloud.clients().sts, USER_ARN)
    assert ACCOUNT not in str(refusal.value)


def test_the_developer_user_is_confirmed():
    assert verify_identity(FakeCloud().clients().sts, USER_ARN) == Identity(account=ACCOUNT, arn=USER_ARN)


# --- Retry limits and timeouts, as the SDK resolves them ----------------------------


def _client(service, config):
    return boto3.client(service, region_name="us-east-1", config=config)


def test_invoke_and_the_model_call_are_each_sent_exactly_once():
    """`max_attempts=1` would mean one retry. These must resolve to one request in total."""
    assert _client("lambda", aws_settings.invoke_config()).meta.config.retries["total_max_attempts"] == 1
    assert _client("bedrock-runtime", aws_settings.bedrock_config()).meta.config.retries["total_max_attempts"] == 1
    assert _client("dynamodb", aws_settings.dynamodb_config()).meta.config.retries["total_max_attempts"] == 2


def test_the_sdk_setting_this_replaced_really_did_send_two_requests():
    from botocore.config import Config

    assert _client("lambda", Config(retries={"max_attempts": 1})).meta.config.retries["total_max_attempts"] == 2


def test_the_timeouts_fit_inside_one_another():
    invoke, bedrock = aws_settings.invoke_config(), aws_settings.bedrock_config()
    assert (bedrock.connect_timeout, bedrock.read_timeout) == (2, 15)
    slowest_model_call = aws_settings.bedrock_worst_case_seconds()
    assert slowest_model_call + aws_settings.dynamodb_worst_case_seconds() < aws_settings.LAMBDA_TIMEOUT_SECONDS
    # The laptop must outwait the function, or it could give up on a request that still creates a draft.
    assert aws_settings.LAMBDA_TIMEOUT_SECONDS < invoke.read_timeout


def test_the_function_builds_its_clients_with_those_limits(monkeypatch):
    built = {}

    def fake_client(service, config=None, **kwargs):
        built[service] = config
        return object()

    monkeypatch.setattr(boto3, "client", fake_client)
    monkeypatch.setenv("DRAFTS_TABLE", "t")
    monkeypatch.setenv("BEDROCK_MODEL_ID", contract.MODEL_ID)
    monkeypatch.setenv("OFFICE_TOKEN_SHA256", json.dumps({"a" * 64: "office-a"}))
    lambda_handler.build_service()
    assert built["bedrock-runtime"].retries == {"total_max_attempts": 1, "mode": "standard"}
    assert built["dynamodb"].retries == {"total_max_attempts": 2, "mode": "standard"}
    assert built["bedrock-runtime"].read_timeout == aws_settings.BEDROCK_READ_TIMEOUT


def test_the_lambda_package_contains_the_settings_the_handler_imports():
    from ops.package import MODULES

    assert "aws_settings.py" in MODULES and "lambda_handler.py" in MODULES
    assert not any(name.startswith("server") or name.startswith("api") for name in MODULES)


# --- One shared, restricted path to the function ------------------------------------


class FakeDeveloperSession:
    """Hands out an STS client only. Asking for anything else fails the test."""

    def __init__(self, cloud):
        self._cloud = cloud

    def client(self, service, config=None):
        assert service == "sts", f"the developer session must never create a {service} client"
        return self._cloud.clients().sts


class FakeInvokerSession:
    def __init__(self, credentials, log):
        self._credentials, self._log = credentials, log

    def client(self, service, config=None):
        client = FakeInvokeClient()
        self._log.append({"service": service, "credentials": self._credentials, "config": config, "client": client})
        return client


class FakeInvokeClient:
    def __init__(self):
        self.sent = []

    def invoke(self, FunctionName, InvocationType, Payload):
        self.sent.append({"FunctionName": FunctionName, "Payload": json.loads(Payload)})
        return {"StatusCode": 200, "Payload": io.BytesIO(b'{"ok": true, "status": 200, "data": {}}')}


@pytest.fixture
def deployed_record(tmp_path):
    record = inventory.new("run-20261229t220000z-0a0b0c0d", Identity(ACCOUNT, USER_ARN))
    record["status"] = inventory.DEPLOYED
    path = tmp_path / "aws-deployment.json"
    inventory.save(record, path)
    return path


@pytest.fixture
def build(tmp_path, deployed_record):
    cloud, made = FakeCloud(), []

    def run(record_path=deployed_record):
        backend = build_live_backend(
            GOOD_ENVIRONMENT, inventory_path=record_path, ledger_path=tmp_path / "ledger.json",
            open_developer_session=lambda environ: (FakeDeveloperSession(cloud), USER_ARN),
            session_from_credentials=lambda credentials: FakeInvokerSession(credentials, made),
        )
        return backend

    run.cloud, run.made = cloud, made
    return run


def test_the_function_is_reached_only_with_the_invoke_only_roles_credentials(build):
    backend = build()

    (assumed,) = build.cloud.made("sts", "assume_role")
    assert assumed[2]["RoleArn"] == f"arn:aws:iam::{ACCOUNT}:role/prior-auth-desk-demo-invoker"
    (client,) = build.made
    assert client["service"] == "lambda"
    assert client["credentials"]["SessionToken"] == "invoker-session-token"
    assert client["config"].retries == {"total_max_attempts": 1, "mode": "standard"}
    assert client["config"].read_timeout > aws_settings.LAMBDA_TIMEOUT_SECONDS

    assert isinstance(backend, BudgetedBackend)
    assert backend.description["backend"] == "lambda" and backend.description["live"] is True
    assert backend.description["function"] == "prior-auth-desk-demo-backend"
    assert backend.description["model_id"] == "us.amazon.nova-2-lite-v1:0"
    assert backend.description["run_id"] == "run-20261229t220000z-0a0b0c0d"
    assert backend.description["model_call_limit"] == contract.MODEL_CALL_LIMIT
    assert ACCOUNT not in json.dumps(backend.description)


@pytest.mark.parametrize("status", ["creating", "create_failed", "deployed_unverified", "delete_failed", "deleted"])
def test_live_mode_needs_a_verified_deployment(build, tmp_path, status):
    record = inventory.new("run-20261229t220000z-0a0b0c0d", Identity(ACCOUNT, USER_ARN))
    record["status"] = status
    inventory.save(record, tmp_path / "other.json")
    with pytest.raises(OpsError, match="No verified deployment"):
        build(tmp_path / "other.json")
    with pytest.raises(OpsError, match="No verified deployment"):
        build(tmp_path / "missing.json")
    assert build.cloud.made("sts", "assume_role") == [] and build.made == []


def test_live_mode_refuses_another_account_and_a_denied_role(build, tmp_path):
    record = inventory.new("run-20261229t220000z-0a0b0c0d", Identity(OTHER_ACCOUNT, "arn"))
    record["status"] = inventory.DEPLOYED
    inventory.save(record, tmp_path / "elsewhere.json")
    with pytest.raises(OpsError, match="not the one this run was deployed to"):
        build(tmp_path / "elsewhere.json")

    build.cloud.fail("sts", "assume_role", access_denied("AssumeRole"))
    with pytest.raises(OpsError, match="invoke-only role") as refusal:
        build()
    assert ACCOUNT not in str(refusal.value)
    assert build.made == []


@pytest.mark.parametrize("change, code", [
    ({"status": "deleting"}, "deployment_changed"),
    ({"status": "deleted"}, "deployment_changed"),
    ({"run_id": "run-20261229t230000z-0e0f0a0b"}, "deployment_changed"),
    ({"stack_id": "a-different-stack-id"}, "deployment_changed"),
    ("removed", "deployment_changed"),
    ("unreadable", "deployment_unknown"),
])
def test_a_running_client_stops_once_the_deployment_is_not_the_one_it_started_with(
        build, deployed_record, change, code):
    """From Codex's review: a server left running must not outlive its deployment."""
    backend = build()
    sent = build.made[0]["client"].sent
    assert backend.invoke(NOTE)["ok"] is True and len(sent) == 1

    if change == "removed":
        deployed_record.unlink()
    elif change == "unreadable":
        deployed_record.write_text("not a deployment record")
    else:
        record = inventory.load(deployed_record)
        record.update(change)
        inventory.save(record, deployed_record)

    for request in (NOTE, JSON_ORDER, {"operation": "whoami", "token": "t", "payload": {}}):
        with pytest.raises(BackendError) as refusal:
            backend.invoke(request)
        assert refusal.value.code == code and "Nothing was sent" in refusal.value.message
    assert len(sent) == 1, "nothing reaches the function after the deployment changed"
    assert backend.ledger.used() == 1, "a refused request does not use a model call attempt"


def test_the_page_server_uses_the_shared_live_path_and_never_falls_back(monkeypatch):
    import ops.live

    sentinel = object()
    monkeypatch.setattr(ops.live, "build_live_backend", lambda environ: sentinel)
    assert server.build_backend({"PRIOR_AUTH_BACKEND": "lambda"}) is sentinel

    def refuse(environ):
        raise OpsError("No verified deployment is recorded for this checkout.")

    monkeypatch.setattr(ops.live, "build_live_backend", refuse)
    with pytest.raises(SystemExit, match="Live mode refused to start"):
        server.build_backend({"PRIOR_AUTH_BACKEND": "lambda"})


def _load_script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_evaluation_uses_the_same_shared_live_path(monkeypatch, tmp_path):
    import ops.live

    evaluate = _load_script("evaluate")
    inner = BudgetedBackend(LambdaBackend(FakeInvokeClient(), "f", "us-east-1"),
                            CallLedger(tmp_path / "ledger.json", "run-x", 3))
    monkeypatch.setattr(ops.live, "build_live_backend", lambda environ: inner)
    monkeypatch.setattr(evaluate, "ROOT", tmp_path)
    (tmp_path / ".secrets").mkdir()
    (tmp_path / ".secrets" / "office_tokens.json").write_text(json.dumps({"tokens": {"office-a": "t"}}))

    backend, tokens = evaluate.build_backend("lambda")
    assert backend.ledger is inner.ledger and tokens == {"office-a": "t"}
    source = (ROOT / "scripts" / "evaluate.py").read_text() + (ROOT / "referral_desk" / "server.py").read_text()
    for direct in ("boto3", "assume_role", 'client("lambda"', "bedrock-runtime", "PRIOR_AUTH_DIRECT_INVOKE"):
        assert direct not in source, f"{direct} must only appear in ops/live.py"


# --- The model call limit -----------------------------------------------------------


NOTE = {"operation": "create_draft", "token": "t", "payload": {"input_kind": "note", "text": "x"}}
JSON_ORDER = {"operation": "create_draft", "token": "t", "payload": {"input_kind": "json", "text": "{}"}}


def test_only_a_note_reaches_the_model():
    assert reaches_the_model(NOTE)
    for other in (JSON_ORDER, {"operation": "whoami", "payload": {}}, {"operation": "get_draft"}, "text", None):
        assert not reaches_the_model(other)


class FailingBackend:
    description = {"backend": "lambda", "live": True}

    def __init__(self):
        self.sent = 0

    def invoke(self, request):
        self.sent += 1
        raise BackendError("lambda_unreachable", "timed out")


def test_attempts_are_counted_before_sending_and_refused_at_the_limit(tmp_path):
    inner = FailingBackend()
    backend = BudgetedBackend(inner, CallLedger(tmp_path / "ledger.json", "run-a", 2))

    for _ in range(2):
        with pytest.raises(BackendError, match="timed out"):
            backend.invoke(NOTE)
    assert backend.ledger.used() == 2, "a failed attempt still counts, because it may have been billed"

    with pytest.raises(BackendError) as refusal:
        backend.invoke(NOTE)
    assert refusal.value.code == "call_budget_exhausted"
    assert inner.sent == 2, "nothing is sent once the limit is reached"

    with pytest.raises(BackendError, match="timed out"):
        backend.invoke(JSON_ORDER)
    assert backend.ledger.used() == 2, "requests that never reach the model are not counted"


def test_the_count_is_shared_between_programs_and_starts_again_for_a_new_run(tmp_path):
    path = tmp_path / "ledger.json"
    page_server, evaluation = CallLedger(path, "run-a", 5), CallLedger(path, "run-a", 5)
    assert [page_server.claim(), evaluation.claim(), page_server.claim()] == [1, 2, 3]
    assert CallLedger(path, "run-b", 5).used() == 0
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    assert page_server.used() == 3, "looking at another run's count leaves this run's count alone"


@pytest.mark.parametrize("contents", [
    "not json", "[]", "{}", '{"runs": {}}', '{"runs": []}', '{"runs": {"run-a": null}}',
    '{"runs": {"run-a": {"run_id": "run-a", "limit": 5, "attempts": -1}}}',
    '{"runs": {"run-a": {"run_id": "run-a", "limit": 5, "attempts": 6}}}',
    '{"runs": {"run-a": {"run_id": "run-a", "limit": 5, "attempts": "2"}}}',
    '{"runs": {"run-a": {"run_id": "run-a", "limit": 5, "attempts": true}}}',
    '{"runs": {"run-a": {"run_id": "run-a", "limit": 99, "attempts": 2}}}',
    '{"runs": {"run-a": {"run_id": "run-b", "limit": 5, "attempts": 2}}}',
    '{"runs": {"run-a": {"run_id": "run-a", "limit": 5}}}',
])
def test_a_count_that_cannot_be_trusted_stops_every_model_call(tmp_path, contents):
    """From Codex's review: a damaged count is unknown, never zero."""
    path = tmp_path / "ledger.json"
    path.write_text(contents)
    inner = FailingBackend()
    backend = BudgetedBackend(inner, CallLedger(path, "run-a", 5))

    with pytest.raises(BackendError) as refusal:
        backend.invoke(NOTE)
    assert refusal.value.code == "call_budget_unknown" and "Nothing was sent" in refusal.value.message
    with pytest.raises(BackendError) as refusal:
        backend.ledger.used()
    assert refusal.value.code == "call_budget_unknown"
    assert inner.sent == 0 and path.read_text() == contents, "nothing is sent and the file is left as found"


def test_the_earlier_one_run_file_keeps_its_count(tmp_path):
    path = tmp_path / "ledger.json"
    path.write_text(json.dumps({"run_id": "run-a", "limit": 5, "attempts": 3}))
    ledger = CallLedger(path, "run-a", 5)
    assert ledger.used() == 3 and ledger.claim() == 4
    assert CallLedger(path, "run-b", 5).claim() == 1
    assert {run: entry["attempts"] for run, entry in json.loads(path.read_text())["runs"].items()} == {
        "run-a": 4, "run-b": 1}
    assert not list(tmp_path.glob("*.tmp")), "the replacement leaves no half-written file behind"


LEDGER_WORKER = """
import sys
from ops.live import CallLedger
from referral_desk.backends import BackendError

ledger, granted = CallLedger(sys.argv[1], sys.argv[2], 40), 0
for _ in range(15):
    try:
        ledger.claim()
        granted += 1
    except BackendError as error:
        assert error.code == "call_budget_exhausted", error.code
print(granted)
"""


def test_separate_programs_cannot_pass_the_limit_together(tmp_path):
    """Eight real processes, two runs, 15 attempts each: 60 asked per run, 40 granted."""
    import subprocess
    import sys

    path = tmp_path / "ledger.json"
    programs = [
        subprocess.Popen([sys.executable, "-c", LEDGER_WORKER, str(path), run], cwd=ROOT,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        for run in ("run-a", "run-b") for _ in range(4)
    ]
    granted = {"run-a": 0, "run-b": 0}
    for program in programs:
        out, err = program.communicate(timeout=60)
        assert program.returncode == 0, err
        granted[program.args[4]] += int(out)
    assert granted == {"run-a": 40, "run-b": 40}
    assert CallLedger(path, "run-a", 40).used() == 40 and CallLedger(path, "run-b", 40).used() == 40


# --- What a run may be called -------------------------------------------------------


LIVE_MODE = {"backend": "lambda", "live": True, "region": "us-east-1"}
OFFLINE_MODE = {"backend": "local", "live": False}
ANSWERED = {"provider": "amazon-bedrock", "model_id": "us.amazon.nova-2-lite-v1:0",
            "input_tokens": 812, "output_tokens": 164}
RULES = {"provider": "keyword-rules", "model_id": None, "input_tokens": None, "output_tokens": None}


def test_live_needs_the_lambda_backend_and_bedrock_usage_on_every_note_draft():
    assert evidence.classify(LIVE_MODE, [ANSWERED, ANSWERED])["kind"] == evidence.LIVE
    assert evidence.classify(OFFLINE_MODE, [RULES, RULES])["kind"] == evidence.OFFLINE


@pytest.mark.parametrize("mode, extractions", [
    (LIVE_MODE, []),  # the badge alone proves nothing
    (LIVE_MODE, [ANSWERED, RULES]),  # one draft did not come from the model
    (LIVE_MODE, [{**ANSWERED, "input_tokens": 0}]),
    (LIVE_MODE, [{**ANSWERED, "output_tokens": None}]),
    (LIVE_MODE, [{**ANSWERED, "model_id": "some.other-model"}]),
    (LIVE_MODE, [{**ANSWERED, "provider": "scripted-test-double"}]),
    (OFFLINE_MODE, [ANSWERED]),  # a local server cannot produce live evidence
    ({"backend": "lambda", "live": False}, [ANSWERED]),
    (None, [ANSWERED]),
])
def test_anything_short_of_that_is_not_called_live(mode, extractions):
    verdict = evidence.classify(mode, extractions)
    assert verdict["kind"] == evidence.NOT_PROVEN
    assert verdict["statement"].startswith("NOT live evidence")


def test_the_evaluation_reports_unanswered_attempts_and_a_lower_bound_cost():
    evaluate = _load_script("evaluate")
    usage = [{**ANSWERED, "latency_ms": 900.0}, {**ANSWERED, "latency_ms": 1100.0}]
    summary = evaluate.summarize_usage(usage, attempts=3, live=True, input_price=0.00033, output_price=0.00275,
                                       price_source="test rates")
    assert summary["model_call_attempts"] == 3 and summary["model_responses_with_usage"] == 2
    assert summary["attempts_without_a_usable_answer"] == 1
    assert summary["estimated_cost_usd"] == round(1624 / 1000 * 0.00033 + 328 / 1000 * 0.00275, 6)
    assert "lower bound" in summary["cost_basis"] and "test rates" in summary["cost_basis"]

    offline = evaluate.summarize_usage([{**RULES, "latency_ms": 0.1}], attempts=1, live=False,
                                       input_price=None, output_price=None, price_source="")
    assert offline["model_call_attempts"] == 0 and offline["estimated_cost_usd"] == 0.0
