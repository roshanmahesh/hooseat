from redis.asyncio import Redis

from app.core.config import get_settings

_client: Redis | None = None

# Bounded timeouts: a hung Redis must turn into a fast error the services can
# handle (fail closed for holds, fail open for confirm/rate limits), not a
# request that hangs until the load balancer gives up.
SOCKET_TIMEOUT_SECONDS = 2.0


def get_redis() -> Redis:
    """Return the process-wide Redis client, creating it on first use.

    redis-py manages its own connection pool, so one client per process is the
    intended usage; FastAPI routes receive it through this dependency.
    """
    global _client
    if _client is None:
        _client = Redis.from_url(
            get_settings().redis_url,
            decode_responses=True,
            socket_connect_timeout=SOCKET_TIMEOUT_SECONDS,
            socket_timeout=SOCKET_TIMEOUT_SECONDS,
        )
    return _client


async def close_redis() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None
