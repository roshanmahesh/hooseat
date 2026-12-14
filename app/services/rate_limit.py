"""Sliding-window rate limiting in Redis.

Algorithm: a sliding window *log*. Each key is a sorted set of request
timestamps; a request is allowed if fewer than `limit` timestamps fall in the
last `window` seconds.

Why this over alternatives:
- Fixed windows ("5 per calendar minute") allow 2x bursts at the boundary:
  5 requests at 0:59 and 5 more at 1:00. For login throttling that defeats the
  point.
- Token buckets are smoother but harder to explain in a Retry-After header.
- The log costs O(limit) memory per key, which is tiny at these limits
  (max 120 entries), and gives an exact Retry-After: when the oldest entry
  in the window ages out.

The whole check-and-record runs in one Lua script, so concurrent requests from
the same user can't both see "4 used" and both be admitted as the 5th. Time
comes from Redis (TIME), not the API servers, so instances with skewed clocks
still share one consistent window.
"""

import logging
import math
import uuid
from dataclasses import dataclass

from redis.asyncio import Redis
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)

SLIDING_WINDOW_LUA = """
-- KEYS[1]=bucket  ARGV: [1]=limit [2]=window_ms [3]=unique member
local t = redis.call('TIME')
local now = t[1] * 1000 + math.floor(t[2] / 1000)
local limit = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now - window)
local count = redis.call('ZCARD', KEYS[1])
if count < limit then
  redis.call('ZADD', KEYS[1], now, ARGV[3])
  redis.call('PEXPIRE', KEYS[1], window)
  return {1, limit - count - 1, 0}
end
local oldest = redis.call('ZRANGE', KEYS[1], 0, 0, 'WITHSCORES')
return {0, 0, tonumber(oldest[2]) + window - now}
"""


@dataclass(frozen=True)
class Limit:
    name: str
    limit: int
    window_seconds: int = 60


@dataclass(frozen=True)
class Decision:
    allowed: bool
    remaining: int
    retry_after_seconds: int


async def hit(redis: Redis, rule: Limit, identity: str) -> Decision:
    """Record one request for `identity` under `rule`.

    Fails open: if Redis is unreachable the request is allowed. Rate limiting
    protects capacity; it is not a correctness guard, and turning a Redis
    outage into a full API outage would be the worse failure.
    """
    key = f"ratelimit:{rule.name}:{identity}"
    try:
        allowed, remaining, retry_ms = await redis.register_script(SLIDING_WINDOW_LUA)(
            keys=[key], args=[rule.limit, rule.window_seconds * 1000, uuid.uuid4().hex]
        )
    except RedisError as exc:
        logger.warning("rate limiter unavailable, allowing request: %s", exc)
        return Decision(True, rule.limit, 0)
    return Decision(bool(allowed), int(remaining), max(1, math.ceil(int(retry_ms) / 1000)))
