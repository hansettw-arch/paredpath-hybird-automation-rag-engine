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
        if not raw:
            return None
        try:
            value = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return None
        return value if isinstance(value, dict) else None

    def set_json(self, key: str, value: dict, ttl_seconds: int = 3600) -> None:
        self.client.setex(key, ttl_seconds, json.dumps(value))

    def increment_rate_limit(self, key: str, window_seconds: int) -> int:
        script = """
        local count = redis.call('INCR', KEYS[1])
        if count == 1 then
            redis.call('EXPIRE', KEYS[1], ARGV[1])
        end
        return count
        """
        return int(self.client.eval(script, 1, key, window_seconds))

    def enqueue_job(self, queue_name: str, payload: dict) -> int:
        return self.client.rpush(queue_name, json.dumps(payload))
