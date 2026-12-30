"""Read-only readiness check. Creates nothing, invokes no model, costs nothing.

It answers four questions before a paid run is proposed:

1. Is this the developer's console-login session, with temporary credentials?
2. Are all six names free?
3. Is the one approved inference profile active, routed only to the three
   approved regions, and is the account authorized for the model?
4. Does the request this project sends, with its forced named tool, pass the
   SDK's own validation?

Prices and the budget alert are reported separately and never change the
result: the developer profile cannot read budgets by design, and the price
lookup is a best-effort cross-check of the recorded rates.
"""

import json

from botocore.exceptions import BotoCoreError, ClientError

from ops import contract, probe
from ops.aws import failure_text
from referral_desk.extraction import TOOL_NAME, build_converse_request

_AWS_ERRORS = (ClientError, BotoCoreError)
MAX_PRICE_PAGES = 40


def credential_summary(credentials):
    """Describe the credentials from the session itself, not from the ARN."""
    frozen = credentials.get_frozen_credentials()
    temporary = bool(frozen.token)
    kind = "temporary, with a session token" if temporary else "LONG-LIVED ACCESS KEY"
    return temporary, f"source “{credentials.method}” · {kind}"


def check_inference_profile(bedrock):
    """Return `(ok, lines)` for the approved cross-region profile."""
    try:
        profile = bedrock.get_inference_profile(inferenceProfileIdentifier=contract.MODEL_ID)
    except _AWS_ERRORS as error:
        return False, [f"could not check: {failure_text(error)}"]
    destinations = sorted(model.get("modelArn", "") for model in profile.get("models", []))
    expected = sorted(contract.foundation_model_arns())
    lines = [
        f"status: {profile.get('status')}",
        "destinations: " + ", ".join(arn.split(":")[3] or "?" for arn in destinations),
    ]
    ok = profile.get("status") == "ACTIVE" and destinations == expected
    if destinations != expected:
        lines.append("the destinations are not exactly the three approved regions")
    return ok, lines


def check_model_availability(bedrock):
    """Return `(ok, lines)` from the Bedrock availability API. No invocation."""
    try:
        answer = bedrock.get_foundation_model_availability(modelId=contract.FOUNDATION_MODEL_ID)
    except _AWS_ERRORS as error:
        return False, [f"could not check: {failure_text(error)}"]
    authorization = answer.get("authorizationStatus")
    entitlement = answer.get("entitlementAvailability")
    region = answer.get("regionAvailability")
    agreement = (answer.get("agreementAvailability") or {}).get("status")
    lines = [f"authorization: {authorization} · entitlement: {entitlement} · region: {region} · agreement: {agreement}"]
    return (authorization, entitlement, region, agreement) == (
        "AUTHORIZED", "AVAILABLE", "AVAILABLE", "AVAILABLE"
    ), lines


def check_request_shape(runtime_client):
    """Validate the real request against the SDK's service model. No network."""
    from botocore.validate import validate_parameters

    request = build_converse_request(contract.MODEL_ID, "Fictional note used only to check the request shape.")
    try:
        validate_parameters(request, runtime_client.meta.service_model.operation_model("Converse").input_shape)
    except Exception as error:  # botocore raises ParamValidationError
        return False, [f"the SDK rejects the request: {failure_text(error)}"]
    forced = request["toolConfig"]["toolChoice"] == {"tool": {"name": TOOL_NAME}}
    return forced, [
        "the SDK accepts the request, with one tool forced by name",
        "the service's own acceptance is confirmed only by the first live call, which fails safe",
    ]


def read_prices(pricing):
    """Best effort: look for the recorded rates among the model's price list entries."""
    found, token, pages = [], None, 0
    while pages < MAX_PRICE_PAGES:
        request = {
            "ServiceCode": "AmazonBedrock",
            "Filters": [{"Type": "TERM_MATCH", "Field": "regionCode", "Value": contract.REGION}],
            "MaxResults": 100,
        }
        if token:
            request["NextToken"] = token
        try:
            page = pricing.get_products(**request)
        except _AWS_ERRORS as error:
            return None, [f"could not read the price list: {failure_text(error)}"]
        for raw in page.get("PriceList", []):
            product = json.loads(raw) if isinstance(raw, str) else raw
            attributes = product.get("product", {}).get("attributes", {})
            if attributes.get("regionCode") != contract.REGION:
                continue
            if attributes.get("model") not in ("Nova 2.0 Lite", "Nova 2 Lite"):
                continue
            # The Price List service uses "Nova2.0Lite". Exclude other tiers and cache rates.
            usage = attributes.get("usagetype", "").replace("Nova2.0Lite", "Nova2Lite")
            if usage not in ("USE1-Nova2Lite-input-tokens", "USE1-Nova2Lite-output-tokens"):
                continue
            for term in product.get("terms", {}).get("OnDemand", {}).values():
                for dimension in term.get("priceDimensions", {}).values():
                    usd = dimension.get("pricePerUnit", {}).get("USD")
                    if dimension.get("unit") == "1K tokens" and usd is not None:
                        found.append((usage, usd))
        token = page.get("NextToken")
        pages += 1
        if not token:
            break

    def listed(side, rate):
        values = [usd for name, usd in found if name == f"USE1-Nova2Lite-{side}-tokens"]
        return bool(values) and all(abs(float(usd) - rate) < 1e-9 for usd in values)

    lines = [f"{len(found)} price entries mention this model in {contract.REGION}"]
    both = (not token and listed("input", contract.PRICE_USD_PER_1K_INPUT_TOKENS)
            and listed("output", contract.PRICE_USD_PER_1K_OUTPUT_TOKENS))
    lines.append(
        "the recorded input and output rates both appear among them" if both
        else "the recorded rates were NOT both found; confirm them in the console before trusting cost estimates"
    )
    return both, lines


def preflight(session, clients, say, check_budget=False):
    """Run every check. Returns 0 only when the required ones all pass."""
    required_ok = True

    temporary, summary = credential_summary(session.get_credentials())
    say(f"Profile:      {contract.PROFILE} · region {contract.REGION}")
    say(f"Identity:     IAM user {contract.DEVELOPER_USER}, matching the profile's recorded login (account not shown)")
    say(f"Credentials:  {summary}")
    if not temporary:
        say("              Stop: this project does not use long-lived access keys.")
        required_ok = False

    say("")
    say("The six names (must all be absent before a deployment):")
    for item in probe.probe_all(clients).values():
        say(f"  {item.state:<8} {item.name}" + (f" · {item.reason}" if item.reason else ""))
        required_ok = required_ok and item.state == probe.ABSENT

    bedrock = session.client("bedrock", region_name=contract.REGION)
    runtime = session.client("bedrock-runtime", region_name=contract.REGION)
    for title, (ok, lines) in (
        (f"Inference profile {contract.MODEL_ID}:", check_inference_profile(bedrock)),
        (f"Model {contract.FOUNDATION_MODEL_ID} (availability API, no invocation):", check_model_availability(bedrock)),
        ("Request shape (checked locally, nothing sent):", check_request_shape(runtime)),
    ):
        say("")
        say(title)
        for line in lines:
            say(f"  {contract.mask(line)}")
        required_ok = required_ok and ok

    say("")
    say("Prices (cross-check only, does not change the result):")
    say(f"  recorded: {contract.PRICE_SOURCE}")
    _, lines = read_prices(session.client("pricing", region_name="us-east-1"))
    for line in lines:
        say(f"  {line}")

    say("")
    say("Budget alert (optional for this profile, does not change the result):")
    if not check_budget:
        say("  not checked here. The developer profile has no budget-read access by design.")
        say("  The owner confirms the budget alert in the console.")
    else:
        try:
            account = clients.sts.get_caller_identity()["Account"]
            budgets = session.client("budgets", region_name="us-east-1").describe_budgets(AccountId=account)
            say(f"  {len(budgets.get('Budgets', []))} budget(s) visible to this profile")
        except _AWS_ERRORS as error:
            if "AccessDenied" in failure_text(error):
                say("  not readable with this profile, as expected. The owner confirms it in the console.")
            else:
                say(f"  could not check: {failure_text(error)}")

    say("")
    say("READY for a deployment proposal." if required_ok else "NOT READY. Resolve the lines above first.")
    return 0 if required_ok else 1
