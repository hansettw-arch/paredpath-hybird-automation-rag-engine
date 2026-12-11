import json
import os
import redis


class CacheQueue:
    def __init__(self, url: str | None = None):
        self.client = redis.from_url(
            url or os.getenv("REDIS_URL", "redis://localhost:6379/0"),
            decode_responses=True,
        )

    def get_json(self, key: str) -> dict | None:
        raw = self.client.get(key)
        return json.loads(raw) if raw else None

    def set_json(self, key: str, value: dict, ttl_seconds: int = 3600) -> None:
        self.client.setex(key, ttl_seconds, json.dumps(value))

    def enqueue_job(self, queue_name: str, payload: dict) -> int:
        return self.client.rpush(queue_name, json.dumps(payload))
