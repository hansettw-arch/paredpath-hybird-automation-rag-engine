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
    out = route_task(task, cache, llm)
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
    first = route_task(task, cache, llm)
    second = route_task(task, cache, llm)
    assert first["mode"] == "llm"
    assert second["mode"] == "cache"
    assert llm.calls == 1


def test_chunk_text_overlap():
    words = " ".join(f"w{i}" for i in range(100))
    chunks = chunk_text(words, size=40, overlap=10)
    assert len(chunks) >= 3
    assert chunks[0].split()[-10:] == chunks[1].split()[:10]
