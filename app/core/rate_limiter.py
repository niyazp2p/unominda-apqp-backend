import hashlib
from typing import Callable, Optional
from fastapi import Depends, HTTPException, Request, status
import redis.asyncio as redis
from app.core.redis import get_redis

# Atomic Sliding-Window Counter Lua Script
RATE_LIMIT_LUA_SCRIPT = """
local key = KEYS[1]
local limit = tonumber(ARGV[1])
local window = tonumber(ARGV[2])

local current = redis.call('INCR', key)
if current == 1 then
    redis.call('EXPIRE', key, window)
end

local ttl = redis.call('TTL', key)
if ttl < 0 then
    redis.call('EXPIRE', key, window)
    ttl = window
end

if current > limit then
    return {0, 0, ttl}
end

return {1, limit - current, ttl}
"""


class RateLimiter:
    """
    Reusable FastAPI dependency for atomic Redis rate limiting.
    Supports custom key extractors (IP address, User ID, or target email/employee_id).
    """

    def __init__(
        self,
        max_requests: int,
        window_seconds: int,
        scope: str,
        key_func: Optional[Callable[[Request], str]] = None,
    ):
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self.scope = scope
        self.key_func = key_func

    @staticmethod
    def _get_client_ip(request: Request) -> str:
        forwarded_for = request.headers.get("X-Forwarded-For")
        if forwarded_for:
            return forwarded_for.split(",")[0].strip()
        return request.client.host if request.client else "unknown"

    async def __call__(
        self,
        request: Request,
        r: redis.Redis = Depends(get_redis),
    ) -> None:
        identifier = (
            self.key_func(request)
            if self.key_func
            else self._get_client_ip(request)
        )
        # Hash identifier to keep Redis keys fixed-length and safe
        hashed_id = hashlib.sha256(identifier.encode("utf-8")).hexdigest()[:24]
        redis_key = f"rl:{self.scope}:{hashed_id}"

        allowed, remaining, retry_after = await r.eval(
            RATE_LIMIT_LUA_SCRIPT,
            1,
            redis_key,
            self.max_requests,
            self.window_seconds,
        )

        # Attach standard rate-limit telemetry to request state for response headers
        request.state.rate_limit_headers = {
            "X-RateLimit-Limit": str(self.max_requests),
            "X-RateLimit-Remaining": str(remaining),
            "X-RateLimit-Reset": str(retry_after),
        }

        if not bool(allowed):
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Rate limit exceeded for {self.scope}. Try again in {retry_after} seconds.",
                headers={
                    "Retry-After": str(retry_after),
                    "X-RateLimit-Limit": str(self.max_requests),
                    "X-RateLimit-Remaining": "0",
                },
            )


# Pre-configured Uno Minda Security Limiters
login_rate_limiter = RateLimiter(
    max_requests=5,
    window_seconds=60,
    scope="auth_login",
)

forgot_password_rate_limiter = RateLimiter(
    max_requests=2,
    window_seconds=3600,
    scope="auth_forgot_password",
)

api_rate_limiter = RateLimiter(
    max_requests=100,
    window_seconds=60,
    scope="api_general",
)