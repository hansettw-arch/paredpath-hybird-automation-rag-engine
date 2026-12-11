import re
from typing import Protocol
from pydantic import BaseModel


class LLMClient(Protocol):
    def classify(self, text: str) -> dict: ...


class CacheStore(Protocol):
    def get_json(self, key: str) -> dict | None: ...
    def set_json(self, key: str, value: dict, ttl_seconds: int = 3600) -> None: ...


class AutomationTask(BaseModel):
    task_id: str
    task_type: str  # "invoice_extract" | "triage_ticket"
    payload: str


def route_task(task: AutomationTask, cache: CacheStore, llm: LLMClient) -> dict:
    cache_key = f"task:{task.task_id}"
    if cached := cache.get_json(cache_key):
        return {"mode": "cache", "result": cached}

    # Deterministic path: zero token cost, sub-millisecond, 100% repeatable
    if task.task_type == "invoice_extract":
        inv = re.search(r"INV-(\d{5})", task.payload)
        amt = re.search(r"\$([0-9]+(?:\.[0-9]{2})?)", task.payload)
        result = {
            "invoice_id": inv.group(1) if inv else None,
            "amount": float(amt.group(1)) if amt else None,
        }
        cache.set_json(cache_key, result)
        return {"mode": "deterministic", "result": result}

    # Probabilistic LLM path: reserved for genuinely unstructured triage
    result = llm.classify(task.payload)
    cache.set_json(cache_key, result)
    return {"mode": "llm", "result": result}
