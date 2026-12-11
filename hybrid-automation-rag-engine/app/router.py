import re
import json
import hashlib
from typing import Protocol
from pydantic import BaseModel, ConfigDict, Field


class LLMClient(Protocol):
    def classify(self, text: str) -> dict: ...


class CacheStore(Protocol):
    def get_json(self, key: str) -> dict | None: ...
    def set_json(self, key: str, value: dict, ttl_seconds: int = 3600) -> None: ...


class AutomationTask(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._-]+$")
    task_type: str = Field(pattern=r"^(invoice_extract|triage_ticket)$")
    payload: str = Field(min_length=1, max_length=20_000)


def route_task(
    task: AutomationTask,
    cache: CacheStore,
    llm: LLMClient,
    tenant_id: str,
    department: str,
) -> dict:
    canonical_request = json.dumps(
        {"task_type": task.task_type, "payload": task.payload},
        sort_keys=True,
        separators=(",", ":"),
    )
    request_hash = hashlib.sha256(canonical_request.encode("utf-8")).hexdigest()
    cache_key = f"task:v3:{tenant_id}:{department}:{request_hash}"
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
