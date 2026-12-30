"""The local FastAPI server and both backend adapters, offline."""

import io
import json

import pytest
from fastapi.testclient import TestClient

from conftest import FIXTURES
from referral_desk.api import create_app
from referral_desk.backends import BackendError, LambdaBackend, LocalBackend
from referral_desk.extraction import KeywordExtractor
from referral_desk.service import Service
from referral_desk.store import InMemoryStore


@pytest.fixture
def local_service(registry):
    return Service(InMemoryStore(), KeywordExtractor(), registry)


@pytest.fixture
def client(local_service):
    return TestClient(create_app(LocalBackend(local_service, "keyword rules (no model)"), FIXTURES))


def auth(tokens, office):
    return {"X-Office-Token": tokens[office]}


def test_the_page_and_its_assets_are_served_from_one_origin(client):
    page = client.get("/")
    assert page.status_code == 200
    assert "Synthetic data only" in page.text
    assert "default-src 'self'" in page.headers["content-security-policy"]
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/styles.css").status_code == 200
    script = client.get("/static/app.js").text
    for storage in ("localStorage", "sessionStorage", "document.cookie", "indexedDB"):
        assert storage not in script


def test_mode_reports_offline_and_needs_no_token(client):
    mode = client.get("/api/mode").json()
    assert mode["live"] is False
    assert mode["backend"] == "local"


def test_every_business_route_requires_a_valid_token(client):
    for method, path in (
        ("GET", "/api/session"), ("GET", "/api/samples"), ("POST", "/api/drafts"),
        ("GET", "/api/drafts/D-1234"), ("PUT", "/api/drafts/D-1234"),
        ("POST", "/api/drafts/D-1234/review"), ("POST", "/api/drafts/D-1234/export"),
    ):
        for headers in ({}, {"X-Office-Token": "not-a-real-token-value-000"}):
            response = client.request(method, path, headers=headers, json={} if method != "GET" else None)
            assert response.status_code == 401, (method, path)
            assert response.json()["error"]["code"] == "invalid_token"


def test_tokens_and_offices_are_not_accepted_in_the_url_or_body(client, tokens):
    headers = auth(tokens, "office-a")
    assert client.get(f"/api/session?token={tokens['office-a']}").status_code == 400
    assert client.get("/api/session?office=office-b", headers=headers).status_code == 400
    response = client.post(
        "/api/drafts", headers=headers,
        json={"input_kind": "json", "text": "{}", "reviewer": "R", "office": "office-b"},
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "office_override_rejected"


def test_samples_offer_both_cases_as_note_and_json(client, tokens):
    samples = client.get("/api/samples", headers=auth(tokens, "office-a")).json()
    assert [sample["id"] for sample in samples] == ["001", "002"]
    assert samples[0]["attachments"] == ["order"]
    assert samples[1]["attachments"] == ["order", "report"]
    assert "000742" in samples[0]["note"] and "000742" in samples[0]["json"]


def test_a_browser_session_can_review_approve_and_download(client, tokens):
    headers = auth(tokens, "office-a")
    sample = client.get("/api/samples", headers=headers).json()[0]
    draft = client.post(
        "/api/drafts", headers=headers,
        json={"input_kind": "note", "text": sample["note"], "attachments": sample["attachments"], "reviewer": "Reviewer A"},
    ).json()
    path = f"/api/drafts/{draft['draft_id']}"
    assert draft["office"] == "office-a"

    blocked = client.post(f"{path}/review", headers=headers, json={"version": 1, "action": "approve", "reviewer": "Reviewer A"})
    assert (blocked.status_code, blocked.json()["error"]["code"]) == (422, "blocking_findings")

    edited = client.put(path, headers=headers, json={"base_version": 1, "attachments": ["order", "report"], "reviewer": "Reviewer A"})
    assert edited.json()["version"] == 2
    approved = client.post(f"{path}/review", headers=headers, json={"version": 2, "action": "approve", "reviewer": "Reviewer A"})
    assert approved.json()["can_export"] is True

    export = client.post(f"{path}/export", headers=headers, json={"version": 2, "reviewer": "Reviewer A"})
    assert export.status_code == 200
    assert export.json()["export"]["fields"]["member_id"] == "000742"
    assert export.headers["cache-control"] == "no-store"

    # The other office gets the same answer as for a draft that never existed.
    other = auth(tokens, "office-b")
    foreign = client.get(path, headers=other)
    assert (foreign.status_code, foreign.json()["error"]["code"]) == (404, "not_found")
    assert "000742" not in foreign.text
    assert client.post(f"{path}/export", headers=other, json={"version": 2, "reviewer": "R"}).status_code == 404
    assert client.get(f"{path}?version=1", headers=headers).json()["status"] == "superseded"


def test_oversized_and_non_json_bodies_are_refused(client, tokens):
    headers = auth(tokens, "office-a")
    big = client.post("/api/drafts", headers=headers, content=b"x" * 40_000)
    assert big.status_code == 413
    assert client.post("/api/drafts", headers=headers, content=b"[1, 2]").status_code == 400
    assert client.post("/api/drafts", headers=headers, content=b"not json").status_code == 400


# --- Lambda adapter, with a stand-in for the AWS client ------------------------


class FakeLambdaClient:
    def __init__(self, service=None, function_error=None, payload=None):
        self._service = service
        self._function_error = function_error
        self._payload = payload
        self.requests = []

    def invoke(self, FunctionName, InvocationType, Payload):
        self.requests.append({"FunctionName": FunctionName, "InvocationType": InvocationType})
        if self._payload is not None:
            body = self._payload
        else:
            body = json.dumps(self._service.handle(json.loads(Payload))).encode("utf-8")
        response = {"StatusCode": 200, "Payload": io.BytesIO(body)}
        if self._function_error:
            response["FunctionError"] = self._function_error
        return response


def test_the_lambda_adapter_passes_requests_through_unchanged(local_service, tokens):
    fake = FakeLambdaClient(local_service)
    backend = LambdaBackend(fake, "prior-auth-desk-fn", "us-east-1", "test-model")
    client = TestClient(create_app(backend, FIXTURES))
    assert client.get("/api/mode").json()["live"] is True
    assert client.get("/api/session", headers=auth(tokens, "office-b")).json()["office"] == "office-b"
    assert client.get("/api/session").status_code == 401
    assert fake.requests[0] == {"FunctionName": "prior-auth-desk-fn", "InvocationType": "RequestResponse"}


def test_a_crashed_function_is_an_error_even_when_invoke_returns_200(tokens):
    crashed = FakeLambdaClient(function_error="Unhandled", payload=b'{"errorMessage": "boom"}')
    backend = LambdaBackend(crashed, "prior-auth-desk-fn", "us-east-1")
    with pytest.raises(BackendError) as failure:
        backend.invoke({"operation": "whoami", "token": tokens["office-a"], "payload": {}})
    assert failure.value.code == "lambda_function_error"

    client = TestClient(create_app(backend, FIXTURES))
    response = client.post(
        "/api/drafts", headers=auth(tokens, "office-a"),
        json={"input_kind": "json", "text": "{}", "reviewer": "R"},
    )
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "lambda_function_error"
    # No sample or fallback data rides along with a cloud failure.
    assert "DEMO" not in response.text and "boom" not in response.text


def test_unreadable_lambda_output_is_an_error(tokens):
    backend = LambdaBackend(FakeLambdaClient(payload=b"<html>"), "prior-auth-desk-fn", "us-east-1")
    with pytest.raises(BackendError) as failure:
        backend.invoke({"operation": "whoami", "token": tokens["office-a"], "payload": {}})
    assert failure.value.code == "lambda_bad_response"
