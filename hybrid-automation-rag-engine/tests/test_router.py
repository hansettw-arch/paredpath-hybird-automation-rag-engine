import pytest

from pydantic import ValidationError

from app.router import AutomationTask, route_task
from app.rag_qdrant import chunk_text


class FakeCache:
    def __init__(self):
        self.store = {}

    def get_json(self, key: str):
        return self.store.get(key)

    def set_json(self, key: str, value: dict, ttl_seconds: int = 3600):
        self.store[key] = value


class FakeLLM:
    def __init__(self):
        self.calls = 0

    def classify(self, text: str) -> dict:
        self.calls += 1
        return {"category": "billing", "urgency": "high"}


def test_deterministic_invoice_skips_llm():
    cache, llm = FakeCache(), FakeLLM()
    task = AutomationTask(
        task_id="t1",
        task_type="invoice_extract",
        payload="Please process INV-48291 for $1250.50 today.",
    )
    out = route_task(
        task, cache, llm, tenant_id="tenant-a", department="finance"
    )
    assert out["mode"] == "deterministic"
    assert out["result"] == {"invoice_id": "48291", "amount": 1250.50}
    assert llm.calls == 0


def test_cache_hit_avoids_repeat_llm_call():
    cache, llm = FakeCache(), FakeLLM()
    task = AutomationTask(
        task_id="t2",
        task_type="triage_ticket",
        payload="Customer cannot reset SSO password.",
    )
    first = route_task(
        task, cache, llm, tenant_id="tenant-a", department="finance"
    )
    second = route_task(
        task, cache, llm, tenant_id="tenant-a", department="finance"
    )
    assert first["mode"] == "llm"
    assert second["mode"] == "cache"
    assert llm.calls == 1


def test_chunk_text_overlap():
    words = " ".join(f"w{i}" for i in range(100))
    chunks = chunk_text(words, size=40, overlap=10)
    assert len(chunks) >= 3
    assert chunks[0].split()[-10:] == chunks[1].split()[:10]


def test_cache_is_not_shared_between_different_payloads():
    cache, llm = FakeCache(), FakeLLM()
    first = AutomationTask(
        task_id="same-id",
        task_type="triage_ticket",
        payload="Customer cannot log in.",
    )
    second = AutomationTask(
        task_id="same-id",
        task_type="triage_ticket",
        payload="Customer requested a refund.",
    )

    assert route_task(
        first, cache, llm, tenant_id="tenant-a", department="finance"
    )["mode"] == "llm"
    assert route_task(
        second, cache, llm, tenant_id="tenant-a", department="finance"
    )["mode"] == "llm"
    assert llm.calls == 2


def test_cache_is_isolated_between_tenants():
    cache, llm = FakeCache(), FakeLLM()
    task = AutomationTask(
        task_id="same-id",
        task_type="triage_ticket",
        payload="Customer cannot log in.",
    )

    route_task(task, cache, llm, tenant_id="tenant-a", department="finance")
    result = route_task(
        task, cache, llm, tenant_id="tenant-b", department="finance"
    )

    assert result["mode"] == "llm"
    assert llm.calls == 2


def test_cache_is_isolated_between_departments():
    cache, llm = FakeCache(), FakeLLM()
    task = AutomationTask(
        task_id="same-id",
        task_type="triage_ticket",
        payload="Customer cannot log in.",
    )

    route_task(task, cache, llm, tenant_id="tenant-a", department="finance")
    result = route_task(task, cache, llm, tenant_id="tenant-a", department="hr")

    assert result["mode"] == "llm"
    assert llm.calls == 2


def test_task_input_rejects_unknown_fields_and_invalid_ids():
    with pytest.raises(ValidationError):
        AutomationTask(
            task_id="../../unsafe",
            task_type="triage_ticket",
            payload="A ticket",
        )

    with pytest.raises(ValidationError):
        AutomationTask.model_validate(
            {
                "task_id": "valid-id",
                "task_type": "triage_ticket",
                "payload": "A ticket",
                "unexpected": "rejected",
            }
        )
