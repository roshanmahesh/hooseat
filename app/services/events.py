"""Seat change fan-out: seat-map cache invalidation + live WebSocket updates.

Every hold/booking change calls seat_changed() after it takes effect. That
does two things in one Redis round trip:
  1. INCR the floor's seat-map version, which invalidates every cached map
     for that floor (see seatmap.py for why a version and not DEL).
  2. PUBLISH the change on floor:{floor_id}. Every API instance subscribes,
     and forwards it to its own WebSocket clients on that floor (ws_hub.py).
     That's what makes live updates work across multiple instances: the
     instance that handled the booking is usually not the one holding a given
     user's socket.

Best effort: a Redis failure here is logged, not raised. The booking already
committed; failing the request now would make the client retry something
that succeeded. Caches also expire on their own (seat_map_cache_seconds).
"""

import json
import logging
from datetime import datetime
from typing import Literal

from redis.asyncio import Redis
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)

SeatStatus = Literal["held", "booked", "free"]
CHANNEL_PREFIX = "floor:"


def channel(floor_id: int) -> str:
    return f"{CHANNEL_PREFIX}{floor_id}"


def version_key(floor_id: int) -> str:
    return f"seatmap:ver:{floor_id}"


async def _send(redis: Redis, floor_id: int, message: dict | None) -> None:
    try:
        async with redis.pipeline(transaction=False) as pipe:
            pipe.incr(version_key(floor_id))
            if message is not None:
                pipe.publish(channel(floor_id), json.dumps(message))
            await pipe.execute()
    except RedisError as exc:
        logger.warning("could not publish seat change for floor %s: %s", floor_id, exc)


async def seat_changed(
    redis: Redis,
    floor_id: int,
    seat_id: int,
    slot_start: datetime,
    slot_end: datetime,
    status: SeatStatus,
) -> None:
    await _send(
        redis,
        floor_id,
        {
            "type": "seat_update",
            "floor_id": floor_id,
            "seat_id": seat_id,
            "slot_start": slot_start.isoformat(),
            "slot_end": slot_end.isoformat(),
            "status": status,
        },
    )


async def floor_changed(redis: Redis, floor_id: int) -> None:
    """Layout changed (admin added/edited/removed a seat): clients refetch."""
    await _send(redis, floor_id, {"type": "floor_updated", "floor_id": floor_id})


async def invalidate(redis: Redis, floor_id: int) -> None:
    """Invalidate cached maps without telling clients anything changed.

    For transient states nobody should act on, e.g. a hold that was taken and
    immediately rolled back because the slot was already booked."""
    await _send(redis, floor_id, None)
