"""Operator commands for the disposable AWS demo stack.

    python -m ops plan         offline: what a run would create, call and cost
    AWS_PROFILE=referral-desk-dev AWS_REGION=us-east-1 python -m ops preflight
    AWS_PROFILE=referral-desk-dev AWS_REGION=us-east-1 python -m ops deploy --confirm prior-auth-desk-demo
    AWS_PROFILE=referral-desk-dev AWS_REGION=us-east-1 python -m ops status
    AWS_PROFILE=referral-desk-dev AWS_REGION=us-east-1 python -m ops teardown --confirm prior-auth-desk-demo

`plan` touches nothing. `preflight` and `status` only read. `deploy` creates
billable resources and `teardown` deletes them, so both need the stack name
typed out and, before that, the owner's explicit approval. No command here
calls a model.
"""

import argparse
import json
import sys
from pathlib import Path

from ops import contract, inventory
from ops.aws import OpsError, clients_for, open_session, verify_identity

ROOT = Path(__file__).resolve().parents[1]
TOKENS_FILE = ROOT / ".secrets" / "office_tokens.json"
EVIDENCE = ROOT / "evidence"


def say(line=""):
    print(contract.mask(line), flush=True)


def connect():
    session, expected_arn = open_session()
    clients = clients_for(session)
    return session, clients, verify_identity(clients.sts, expected_arn)


def write_evidence(record, stage):
    from ops.deploy import sanitized_summary

    EVIDENCE.mkdir(exist_ok=True)
    path = EVIDENCE / f"aws-{stage}-{record['run_id']}.json"
    path.write_text(contract.mask(json.dumps(sanitized_summary(record), indent=2)) + "\n", encoding="utf-8")
    say(f"Sanitized record written to {path.relative_to(ROOT)}")


def command_plan(_args):
    from referral_desk import aws_settings

    note_calls, attempts = 13, contract.MODEL_CALL_LIMIT
    # Illustrative usage, including schema and instructions. The input limit
    # counts characters, so actual billed tokens may be different.
    per_call = 5.5 * contract.PRICE_USD_PER_1K_INPUT_TOKENS + 0.9 * contract.PRICE_USD_PER_1K_OUTPUT_TOKENS
    say("Plan for one bounded live run. Nothing here has been done.")
    say("")
    say(f"Account and region: profile {contract.PROFILE}, {contract.REGION} only, IAM user {contract.DEVELOPER_USER}.")
    say("Created by one CloudFormation CreateStack (no service role, no change set, never updated):")
    for key in contract.RESOURCE_KEYS:
        say(f"  {contract.RESOURCE_NAMES[key]}")
    say(f"Tags on the stack and every resource: {contract.PROJECT_TAG_KEY}={contract.PROJECT_TAG_VALUE}, "
        f"{contract.RUN_TAG_KEY}=<unique per run>.")
    say(f"Both roles carry the existing boundary {contract.BOUNDARY_POLICY_NAME}. No managed policy is created or attached.")
    say("")
    say(f"Model: {contract.MODEL_ID}, called only from inside the function.")
    say(f"  One request per note, no retry at any layer. Hard limit: {attempts} attempts per run, counted before sending.")
    say(f"  One evaluation pass and one recorded walkthrough use {note_calls} attempts (10 + 3).")
    say(f"  Timeouts: model {aws_settings.bedrock_worst_case_seconds()} s, function "
        f"{aws_settings.LAMBDA_TIMEOUT_SECONDS} s, laptop waits {aws_settings.INVOKE_READ_TIMEOUT} s.")
    say("")
    say(f"Estimated model cost at 5,500 input and 900 output tokens per request: "
        f"{attempts} x ${per_call:.5f} = ${attempts * per_call:.2f}.")
    say("  This is an estimate. AWS does not enforce a dollar cap for this run.")
    say(f"  Rates: {contract.PRICE_SOURCE}.")
    say("  A failed or timed-out attempt may still be billed, so the estimate counts attempts.")
    say("  Lambda, DynamoDB on-demand and log ingestion are billed separately.")
    say("  Nothing has an hourly charge. Idle cost after teardown: none expected.")
    say("")
    say("Cleanup: `python -m ops teardown` sends one DeleteStack to the recorded stack ID after checking")
    say("  account, region, stack membership, resource identities and run tags. It then checks all six names.")
    return 0


def command_preflight(args):
    from ops.preflight import preflight

    session, clients, _ = connect()
    return preflight(session, clients, say, check_budget=args.check_budget)


def command_status(_args):
    from ops import probe

    _, clients, identity = connect()
    record = inventory.load()
    if record is None:
        say("No deployment is recorded for this checkout.")
    else:
        same = record["account_id"] == identity.account
        say(f"Recorded run: {record['run_id']} · status {record['status']} · same account as this session: {same}")
    say("The six names, read-only:")
    for item in probe.probe_all(clients).values():
        detail = f" · {item.ids.get('status')}" if item.key == "stack" and item.ids else ""
        say(f"  {item.state:<8} {item.name}{detail}" + (f" · {item.reason}" if item.reason else ""))
    return 0


def command_deploy(args):
    from ops.deploy import deploy
    from ops.package import build

    if args.confirm != contract.STACK_NAME:
        raise OpsError(f"Type the stack name to proceed: --confirm {contract.STACK_NAME}")
    if not TOKENS_FILE.is_file():
        raise OpsError("No office tokens yet. Run: python scripts/make_demo_tokens.py")
    # Only the digests are sent. The tokens themselves stay in .secrets/.
    digests = json.loads(TOKENS_FILE.read_text(encoding="utf-8"))["digests"]
    template = (ROOT / "infra" / "template.yaml").read_text(encoding="utf-8")
    zip_bytes = build()

    _, clients, identity = connect()
    earlier = inventory.load()
    try:
        record = deploy(clients, identity, template, json.dumps(digests), zip_bytes, say)
    finally:
        latest = inventory.load()
        if latest is not None and (earlier is None or latest["run_id"] != earlier["run_id"]):
            write_evidence(latest, "deploy")
    say(f"Deployed and verified. Run ID {record['run_id']}. Nothing has been invoked yet.")
    return 0


def command_teardown(args):
    from ops.teardown import teardown

    if args.confirm != contract.STACK_NAME:
        raise OpsError(f"Type the stack name to proceed: --confirm {contract.STACK_NAME}")
    _, clients, identity = connect()
    try:
        return teardown(clients, identity, say)
    finally:
        latest = inventory.load()
        if latest is not None:
            write_evidence(latest, "teardown")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m ops", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("plan").set_defaults(run=command_plan)
    preflight_parser = commands.add_parser("preflight")
    preflight_parser.add_argument("--check-budget", action="store_true")
    preflight_parser.set_defaults(run=command_preflight)
    commands.add_parser("status").set_defaults(run=command_status)
    for name, run in (("deploy", command_deploy), ("teardown", command_teardown)):
        sub = commands.add_parser(name)
        sub.add_argument("--confirm", default="")
        sub.set_defaults(run=run)
    args = parser.parse_args(argv)
    try:
        return args.run(args)
    except OpsError as error:
        say(f"STOPPED: {error}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
