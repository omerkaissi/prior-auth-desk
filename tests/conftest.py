"""Shared fixtures. Everything here is offline and uses fictional records."""

import os
import secrets
from pathlib import Path

import pytest

from referral_desk.extraction import KeywordExtractor
from referral_desk.offices import TokenRegistry
from referral_desk.service import Service
from referral_desk.store import DynamoStore, InMemoryStore

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "data" / "synthetic"
TABLE = "prior-auth-desk-test"


@pytest.fixture(autouse=True)
def no_real_aws(monkeypatch):
    """Fake credentials, so a stray client could never reach a real account."""
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.delenv("AWS_PROFILE", raising=False)


@pytest.fixture
def tokens():
    """Fresh random tokens per test. None is ever written to disk."""
    return {"office-a": secrets.token_urlsafe(24), "office-b": secrets.token_urlsafe(24)}


@pytest.fixture
def registry(tokens):
    return TokenRegistry.from_tokens({token: office for office, token in tokens.items()})


@pytest.fixture
def dynamo_client():
    import boto3
    from moto import mock_aws

    with mock_aws():
        client = boto3.client("dynamodb", region_name="us-east-1")
        client.create_table(
            TableName=TABLE,
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[
                {"AttributeName": "pk", "AttributeType": "S"},
                {"AttributeName": "sk", "AttributeType": "S"},
            ],
            KeySchema=[
                {"AttributeName": "pk", "KeyType": "HASH"},
                {"AttributeName": "sk", "KeyType": "RANGE"},
            ],
        )
        yield client


@pytest.fixture(params=["memory", "dynamodb"])
def store(request):
    """Every test that takes `store` runs against both implementations."""
    if request.param == "memory":
        return InMemoryStore()
    return DynamoStore(request.getfixturevalue("dynamo_client"), TABLE)


@pytest.fixture
def make_service(store, registry):
    def build(extractor=None):
        return Service(store, extractor or KeywordExtractor(), registry)

    return build


@pytest.fixture
def service(make_service):
    return make_service()


@pytest.fixture
def note_001():
    return (FIXTURES / "notes" / "mri_order.txt").read_text(encoding="utf-8")


@pytest.fixture
def note_002():
    return (FIXTURES / "notes" / "mri_order_no_facility.txt").read_text(encoding="utf-8")


@pytest.fixture
def json_001():
    return (FIXTURES / "mri_order.json").read_text(encoding="utf-8")


@pytest.fixture
def json_002():
    return (FIXTURES / "mri_order_no_facility.json").read_text(encoding="utf-8")


class Caller:
    """Calls the service as one office and unwraps the response."""

    def __init__(self, service, token, reviewer):
        self.service = service
        self.token = token
        self.reviewer = reviewer

    def raw(self, operation, **payload):
        return self.service.handle({"operation": operation, "token": self.token, "payload": payload})

    def ok(self, operation, **payload):
        response = self.raw(operation, **payload)
        assert response["ok"], response
        return response["data"]

    def denied(self, operation, **payload):
        response = self.raw(operation, **payload)
        assert not response["ok"], response
        return response["status"], response["error"]["code"]

    def create_json(self, text, attachments=None):
        payload = {"input_kind": "json", "text": text, "reviewer": self.reviewer}
        if attachments is not None:
            payload["attachments"] = attachments
        return self.ok("create_draft", **payload)

    def create_note(self, text, attachments):
        return self.ok("create_draft", input_kind="note", text=text, attachments=attachments, reviewer=self.reviewer)


@pytest.fixture
def office_a(service, tokens):
    return Caller(service, tokens["office-a"], "Reviewer A (demo)")


@pytest.fixture
def office_b(service, tokens):
    return Caller(service, tokens["office-b"], "Reviewer B (demo)")


def codes(draft, blocking=None):
    return [
        finding["code"]
        for finding in draft["findings"]
        if blocking is None or finding["blocking"] is blocking
    ]


def supported(value, evidence):
    return {"value": value, "evidence": evidence, "other_values": []}


def blank():
    return {"value": None, "evidence": None, "other_values": []}
