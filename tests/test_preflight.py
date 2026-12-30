"""The read-only readiness check, with stand-in clients. Nothing is invoked."""

import json
from types import SimpleNamespace

import boto3
import pytest

from fake_aws import ACCOUNT, access_denied
from ops import contract, preflight


class FakeBedrockControl:
    def __init__(self, profile=None, availability=None, error=None):
        self._profile, self._availability, self._error = profile, availability, error
        self.calls = []

    def get_inference_profile(self, inferenceProfileIdentifier):
        self.calls.append(("get_inference_profile", inferenceProfileIdentifier))
        if self._error:
            raise self._error
        return self._profile

    def get_foundation_model_availability(self, modelId):
        self.calls.append(("get_foundation_model_availability", modelId))
        if self._error:
            raise self._error
        return self._availability


def approved_profile():
    return {"status": "ACTIVE", "models": [{"modelArn": arn} for arn in contract.foundation_model_arns()]}


def test_the_approved_profile_must_be_active_and_route_to_exactly_three_regions():
    bedrock = FakeBedrockControl(profile=approved_profile())
    ok, lines = preflight.check_inference_profile(bedrock)
    assert ok and "us-east-1, us-east-2, us-west-2" in lines[1]
    assert bedrock.calls == [("get_inference_profile", "us.amazon.nova-2-lite-v1:0")]

    wider = approved_profile()
    wider["models"].append({"modelArn": "arn:aws:bedrock:eu-west-1::foundation-model/amazon.nova-2-lite-v1:0"})
    assert preflight.check_inference_profile(FakeBedrockControl(profile=wider))[0] is False
    assert preflight.check_inference_profile(FakeBedrockControl(profile={**approved_profile(), "status": "LEGACY"}))[0] is False


def test_availability_uses_the_availability_api_and_needs_all_four_answers():
    good = {"authorizationStatus": "AUTHORIZED", "entitlementAvailability": "AVAILABLE",
            "regionAvailability": "AVAILABLE", "agreementAvailability": {"status": "AVAILABLE"}}
    bedrock = FakeBedrockControl(availability=good)
    assert preflight.check_model_availability(bedrock)[0] is True
    assert bedrock.calls == [("get_foundation_model_availability", "amazon.nova-2-lite-v1:0")]
    for key, value in (("authorizationStatus", "NOT_AUTHORIZED"), ("entitlementAvailability", "NOT_AVAILABLE"),
                       ("regionAvailability", "NOT_AVAILABLE"),
                       # From Codex's review: an agreement that is pending or missing is not ready.
                       ("agreementAvailability", {"status": "PENDING"}), ("agreementAvailability", {}),
                       ("agreementAvailability", None)):
        assert preflight.check_model_availability(FakeBedrockControl(availability={**good, key: value}))[0] is False


def test_a_check_that_cannot_be_made_is_a_failure_and_hides_the_account():
    for check in (preflight.check_inference_profile, preflight.check_model_availability):
        ok, lines = check(FakeBedrockControl(error=access_denied()))
        assert ok is False and lines[0].startswith("could not check: AccessDenied")
        assert ACCOUNT not in lines[0]


def test_the_real_request_passes_the_sdks_own_validation_with_the_tool_forced_by_name():
    runtime = boto3.client("bedrock-runtime", region_name="us-east-1")
    ok, lines = preflight.check_request_shape(runtime)
    assert ok and "forced by name" in lines[0]
    assert "first live call" in lines[1], "local validation must not be presented as the service's answer"


@pytest.mark.parametrize("token, temporary, wording", [
    ("session-token", True, "temporary"),
    (None, False, "LONG-LIVED ACCESS KEY"),
])
def test_credentials_are_described_from_the_session_not_from_the_user_arn(token, temporary, wording):
    credentials = SimpleNamespace(method="login", get_frozen_credentials=lambda: SimpleNamespace(token=token))
    is_temporary, summary = preflight.credential_summary(credentials)
    assert is_temporary is temporary and wording in summary and "login" in summary


class FakePricing:
    def __init__(self, pages=None, error=None):
        self._pages, self._error, self.requests = pages or [], error, []

    def get_products(self, **request):
        self.requests.append(request)
        if self._error:
            raise self._error
        index = int(request.get("NextToken", 0))
        page = {"PriceList": self._pages[index]}
        if index + 1 < len(self._pages):
            page["NextToken"] = str(index + 1)
        return page


def product(model, usagetype, usd):
    return json.dumps({
        "product": {"attributes": {"model": model, "usagetype": usagetype, "regionCode": "us-east-1"}},
        "terms": {"OnDemand": {"t": {"priceDimensions": {"d": {"unit": "1K tokens", "pricePerUnit": {"USD": usd}}}}}},
    })


def test_the_price_lookup_is_a_cross_check_that_reads_every_page():
    pricing = FakePricing(pages=[
        [product("Nova 2 Lite", "USE1-Nova2Lite-input-tokens", "0.0003300000"), product("Other Model", "x", "0.00275")],
        [product("Nova 2 Lite", "USE1-Nova2Lite-output-tokens", "0.0027500000")],
    ])
    both, lines = preflight.read_prices(pricing)
    assert both is True and lines[0].startswith("2 price entries")
    assert len(pricing.requests) == 2
    assert pricing.requests[0]["Filters"] == [{"Type": "TERM_MATCH", "Field": "regionCode", "Value": "us-east-1"}]

    changed, lines = preflight.read_prices(FakePricing(pages=[[product("Nova 2 Lite", "input", "0.0005")]]))
    assert changed is False and "NOT both found" in lines[1]

    unreadable, lines = preflight.read_prices(FakePricing(error=access_denied()))
    assert unreadable is None and lines[0].startswith("could not read the price list")


def test_only_the_standard_input_and_output_rates_are_compared():
    """From Codex's review. The spelling "Nova 2.0 Lite" is what Codex observed in the price list."""
    standard = [product("Nova 2.0 Lite", "USE1-Nova2.0Lite-input-tokens", "0.0003300000"),
                product("Nova 2.0 Lite", "USE1-Nova2.0Lite-output-tokens", "0.0027500000")]
    # Invented entries standing in for other tiers and other models.
    others = [product("Nova 2.0 Lite", "USE1-Nova2.0Lite-input-tokens-batch", "0.0001650000"),
              product("Nova 2.0 Lite", "USE1-Nova2.0Lite-cache-read-input-tokens", "0.0000825000"),
              product("Nova 2.0 Pro", "USE1-Nova2.0Pro-input-tokens", "0.0027500000")]
    both, lines = preflight.read_prices(FakePricing(pages=[standard + others]))
    assert both is True and lines[0].startswith("2 price entries")

    # A second, different standard rate for one side is a disagreement, not a match.
    conflicting = standard + [product("Nova 2.0 Lite", "USE1-Nova2.0Lite-input-tokens", "0.0006000000")]
    assert preflight.read_prices(FakePricing(pages=[conflicting]))[0] is False

    # Another region's entry never counts, even at the right rate.
    elsewhere = json.loads(standard[0])
    elsewhere["product"]["attributes"]["regionCode"] = "us-west-2"
    assert preflight.read_prices(FakePricing(pages=[[json.dumps(elsewhere), standard[1]]]))[0] is False

    # Stopping at the page limit means the list was not read to the end.
    endless = FakePricing(pages=[standard] * (preflight.MAX_PRICE_PAGES + 1))
    assert preflight.read_prices(endless)[0] is False
    assert len(endless.requests) == preflight.MAX_PRICE_PAGES
