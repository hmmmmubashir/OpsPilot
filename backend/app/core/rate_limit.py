"""Redis-backed fixed-window rate limiter for authentication endpoints."""

import logging
from functools import lru_cache

from redis import Redis
from redis.exceptions import RedisError

from app.core.config import Settings, get_settings

logger = logging.getLogger(__name__)


class RateLimitExceededError(Exception):
    """Raised when an action exceeds its configured rate-limit window."""

    def __init__(self, retry_after_seconds: int) -> None:
        self.retry_after_seconds = max(1, retry_after_seconds)
        super().__init__(
            f"Too many requests. Please retry in {self.retry_after_seconds} seconds."
        )


class RedisRateLimiter:
    """Simple atomic Redis fixed-window rate limiter."""

    def __init__(self, client: Redis, key_prefix: str = "opspilot:ratelimit") -> None:
        self._client = client
        self._key_prefix = key_prefix

    def check(self, scope: str, identifier: str, limit: int, window_seconds: int) -> None:
        """Increment counter for (scope, identifier) and raise if limit is exceeded."""
        key = f"{self._key_prefix}:{scope}:{identifier}"
        try:
            pipeline = self._client.pipeline()
            pipeline.incr(key)
            pipeline.ttl(key)
            count, ttl = pipeline.execute()

            if count == 1 or ttl == -1:
                self._client.expire(key, window_seconds)
                ttl = window_seconds

            if int(count) > limit:
                retry_after = int(ttl) if isinstance(ttl, int) and ttl > 0 else window_seconds
                raise RateLimitExceededError(retry_after)
        except RateLimitExceededError:
            raise
        except RedisError:
            # Fail open on transient local Redis connection errors while logging safely.
            logger.warning("Redis rate limiter unavailable for scope=%s; allowing request.", scope)


@lru_cache
def _get_redis_client(host: str, port: int, db: int) -> Redis:
    """Create a cached Redis client instance."""
    return Redis(
        host=host,
        port=port,
        db=db,
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=2,
    )


def get_rate_limiter(settings: Settings | None = None) -> RedisRateLimiter | None:
    """Return a RedisRateLimiter when rate limiting is enabled, else None."""
    resolved = settings or get_settings()
    if not resolved.auth_rate_limit_enabled:
        return None
    client = _get_redis_client(resolved.redis_host, resolved.redis_port, resolved.redis_db)
    return RedisRateLimiter(client)
