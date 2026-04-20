import redis.asyncio as aioredis
from app.config import settings

_redis: aioredis.Redis | None = None


async def _get_redis() -> aioredis.Redis:
    global _redis
    if _redis is None:
        _redis = aioredis.from_url(settings.redis_url, decode_responses=True)
    return _redis


QUEUE_KEY = "agent:runs:queue"


async def enqueue_run(run_id: str) -> None:
    """Push run_id onto the right side of the Redis list (FIFO)."""
    r = await _get_redis()
    await r.rpush(QUEUE_KEY, run_id)


async def dequeue_run(timeout: int = 5) -> str | None:
    """Block-pop from the left (worker side). Returns run_id or None on timeout."""
    r = await _get_redis()
    result = await r.blpop(QUEUE_KEY, timeout=timeout)
    if result:
        _, run_id = result
        return run_id
    return None
