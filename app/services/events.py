"""Seat change notifications. Phase 4 wires this to the seat-map cache and
WebSocket fan-out; until then it is a no-op hook services already call."""

from datetime import datetime
from typing import Literal

from redis.asyncio import Redis

SeatStatus = Literal["held", "booked", "free"]


async def seat_changed(
    redis: Redis,
    floor_id: int,
    seat_id: int,
    slot_start: datetime,
    slot_end: datetime,
    status: SeatStatus,
) -> None:
    return None
