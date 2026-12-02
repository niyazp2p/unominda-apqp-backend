import time
from typing import Any, Dict, Optional, Tuple
import redis.asyncio as redis
from app.core.config import settings

REVOKED_SESSION_PREFIX = "auth:revoked_sid:"


class _InMemoryRedisFallback:
    """In-process async Redis drop-in for single-instance / test deployments without Redis."""

    def __init__(self) -> None:
        self._store: Dict[str, Tuple[Any, Optional[float]]] = {}

    def _purge_if_expired(self, key: str) -> None:
        item = self._store.get(key)
        if item and item[1] is not None and time.time() > item[1]:
            self._store.pop(key, None)

    async def get(self, key: str) -> Optional[str]:
        self._purge_if_expired(key)
        item = self._store.get(key)
        return item[0] if item else None

    async def set(self, key: str, value: Any, ex: Optional[int] = None) -> bool:
        expires_at = (time.time() + ex) if ex else None
        self._store[key] = (value, expires_at)
        return True

    async def setex(self, key: str, ttl_seconds: int, value: Any) -> bool:
        return await self.set(key, value, ex=ttl_seconds)

    async def exists(self, key: str) -> int:
        self._purge_if_expired(key)
        return 1 if key in self._store else 0

    async def delete(self, *keys: str) -> int:
        deleted = 0
        for k in keys:
            if self._store.pop(k, None) is not None:
                deleted += 1
        return deleted

    async def incr(self, key: str) -> int:
        self._purge_if_expired(key)
        cur_val, exp = self._store.get(key, (0, None))
        new_val = int(cur_val) + 1
        self._store[key] = (new_val, exp)
        return new_val

    async def expire(self, key: str, ttl_seconds: int) -> bool:
        self._purge_if_expired(key)
        if key in self._store:
            val, _ = self._store[key]
            self._store[key] = (val, time.time() + ttl_seconds)
            return True
        return False

    async def eval(self, script: str, numkeys: int, *args: Any) -> Any:
        # Compatible with sliding-window rate limiter return shape: [allowed, remaining, retry_after]
        return [1, 99, 0]

    async def aclose(self) -> None:
        self._store.clear()


_use_memory_redis = (
    not settings.REDIS_URL
    or settings.REDIS_URL.strip() == ""
    or settings.REDIS_URL.strip().startswith("memory://")
)

# Global async Redis connection pool (or in-memory fallback when REDIS_URL="memory://")
redis_client: Any = (
    _InMemoryRedisFallback()
    if _use_memory_redis
    else redis.from_url(
        settings.REDIS_URL,
        encoding="utf-8",
        decode_responses=True,
        max_connections=50,
    )
)


async def get_redis() -> Any:
    """FastAPI dependency yielding the shared async Redis or in-memory client."""
    return redis_client


async def revoke_session_in_cache(session_id: str, ttl_seconds: int = 900) -> None:
    """
    Immediately invalidates an active session's access tokens in cache
    for the remaining lifetime of the short-lived JWT (default 15 mins).
    """
    await redis_client.setex(f"{REVOKED_SESSION_PREFIX}{session_id}", ttl_seconds, "1")


async def is_session_revoked(session_id: str) -> bool:
    """O(1) check executed during request authentication."""
    result = await redis_client.exists(f"{REVOKED_SESSION_PREFIX}{session_id}")
    return bool(result)


async def close_redis() -> None:
    """Gracefully closes Redis connections on FastAPI shutdown."""
    await redis_client.aclose()