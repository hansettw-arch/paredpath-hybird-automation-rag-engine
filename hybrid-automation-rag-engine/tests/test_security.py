import json
import sys
import types
from typing import cast

from fastapi.testclient import TestClient
from fastapi import HTTPException
import pytest
from qdrant_client import QdrantClient

from app import main
from app.auth import Principal, authenticate_api_key
from app.privacy import redact_sensitive_data
from app.rag_qdrant import search_docs, upsert_chunks


KEY_ONE = "test-api-key-for-tenant-one-with-32chars"
KEY_TWO = "test-api-key-for-tenant-two-with-32chars"


def configure_keys(monkeypatch):
    monkeypatch.setenv(
        "API_KEYS",
        json.dumps(
            {
                KEY_ONE: {"tenant_id": "tenant-one", "department": "finance"},
                KEY_TWO: {"tenant_id": "tenant-two", "department": "hr"},
            }
        ),
    )
    monkeypatch.setenv("ALLOWED_DEPTS", "finance,hr")


def test_api_key_resolves_a_fixed_tenant_and_department(monkeypatch):
    configure_keys(monkeypatch)

    principal = authenticate_api_key(KEY_ONE)

    assert principal.tenant_id == "tenant-one"
    assert principal.department == "finance"
    assert authenticate_api_key(KEY_TWO).department == "hr"


def test_api_key_rejects_unconfigured_departments(monkeypatch):
    configure_keys(monkeypatch)
    monkeypatch.setenv("ALLOWED_DEPTS", "finance")

    with pytest.raises(HTTPException) as exc_info:
        authenticate_api_key(KEY_TWO)
    assert exc_info.value.status_code == 503


def test_sensitive_values_are_redacted_before_llm_submission():
    redacted = redact_sensitive_data(
        "Contact user@example.com or 212-555-0101; SSN 123-45-6789."
    )

    assert "user@example.com" not in redacted
    assert "212-555-0101" not in redacted
    assert "123-45-6789" not in redacted
    assert redacted.count("[REDACTED]") == 3


def test_llm_request_redacts_sensitive_text_and_disables_storage(monkeypatch):
    observed = {}

    class FakeOpenAI:
        def __init__(self, **kwargs):
            observed["client_options"] = kwargs
            self.chat = types.SimpleNamespace(completions=self)

        def create(self, **kwargs):
            observed["request"] = kwargs
            message = types.SimpleNamespace(
                content='{"category":"support","urgency":"low"}'
            )
            return types.SimpleNamespace(
                choices=[types.SimpleNamespace(message=message)]
            )

    monkeypatch.setenv("OPENAI_API_KEY", "not-a-real-api-key")
    monkeypatch.setitem(
        sys.modules, "openai", types.SimpleNamespace(OpenAI=FakeOpenAI)
    )

    assert main.OpenAIClassifier().classify(
        "Email user@example.com; password=secret123"
    ) == {"raw": '{"category":"support","urgency":"low"}'}
    request = observed["request"]
    assert request["store"] is False
    assert "user@example.com" not in request["messages"][1]["content"]
    assert "secret123" not in request["messages"][1]["content"]
    assert "untrusted data" in request["messages"][0]["content"]


def test_qdrant_reads_and_writes_are_scoped_to_principal():
    principal = Principal(
        tenant_id="tenant-one",
        department="finance",
        credential_id="0123456789abcdef",
    )

    class FakeQdrant:
        points = None
        query_filter = None

        def upsert(self, **kwargs):
            self.points = kwargs["points"]

        def query_points(self, **kwargs):
            self.query_filter = kwargs["query_filter"]
            return self.query_filter

    client = FakeQdrant()
    qdrant = cast(QdrantClient, client)
    assert upsert_chunks(qdrant, ["invoice"], [[0.1, 0.2]], principal) == 1
    assert client.points[0].payload == {
        "text": "invoice",
        "tenant_id": "tenant-one",
        "dept": "finance",
    }

    search_docs(qdrant, [0.1, 0.2], principal)
    conditions = client.query_filter.must
    assert {condition.key: condition.match.value for condition in conditions} == {
        "tenant_id": "tenant-one",
        "dept": "finance",
    }


def test_automate_requires_api_key_and_rate_limits(monkeypatch):
    configure_keys(monkeypatch)
    monkeypatch.setenv("RATE_LIMIT_REQUESTS", "1")
    monkeypatch.setenv("RATE_LIMIT_WINDOW_SECONDS", "60")
    rate_counts = {}
    cache_values = {}

    class FakeCache:
        def increment_rate_limit(self, key, _window_seconds):
            self.window_seconds = _window_seconds
            rate_counts[key] = rate_counts.get(key, 0) + 1
            return rate_counts[key]

        def get_json(self, key):
            return cache_values.get(key)

        def set_json(self, key, value, _ttl_seconds=3600):
            self.ttl_seconds = _ttl_seconds
            cache_values[key] = value

    class FakeClassifier:
        def classify(self, _text):
            self.last_text = _text
            return {"category": "billing", "urgency": "high"}

    monkeypatch.setattr(main, "CacheQueue", FakeCache)
    monkeypatch.setattr(main, "OpenAIClassifier", FakeClassifier)

    with TestClient(main.app) as client:
        body = {
            "task_id": "task-1",
            "task_type": "triage_ticket",
            "payload": "Cannot log in",
        }
        assert client.post("/automate", json=body).status_code == 401
        headers = {"X-API-Key": KEY_ONE}
        assert client.post("/automate", json=body, headers=headers).status_code == 200
        assert client.post("/automate", json=body, headers=headers).status_code == 429
