"""Per-floor seat map for one campus day, cached in Redis.

Caching strategy: versioned keys, not delete-on-write.
    seatmap:ver:{floor_id}                    INCR on every change (events.py)
    seatmap:{floor_id}:{date}:{version}       the rendered JSON, short TTL

Why not just DEL the cached map when something changes? The classic race:
  reader computes the map from DB+Redis  ->  writer books a seat and DELs the
  cache  ->  reader (still holding its old result) SETs the cache. The stale
  map now sits in cache until TTL. With versions, the reader read version N
  before computing and writes under key N; the writer bumped the version to
  N+1, so nobody ever reads key N again. Stale entries just age out.

Stampede control: when the version bumps, every in-flight reader misses at
once. A per-process single-flight lock means one coroutine per instance
rebuilds the map and the rest await its result, so a burst of 1,000 reads
costs Postgres one query per instance, not 1,000.
"""

import asyncio
import json
import logging
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import clock
from app.core.config import get_settings
from app.models import ReservationSlot, Seat
from app.services import catalog, holds
from app.services.events import version_key
from app.services.slots import SLOT, slot_starts

logger = logging.getLogger(__name__)

_inflight: dict[str, asyncio.Future] = {}


def campus_tz() -> ZoneInfo:
    return ZoneInfo(get_settings().campus_timezone)


def today() -> date:
    return clock.utcnow().astimezone(campus_tz()).date()


def day_bounds(day: date) -> tuple[datetime, datetime]:
    tz = campus_tz()
    start = datetime.combine(day, time(0), tz).astimezone(UTC)
    # Next local midnight, not start + 24h: DST days are 23 or 25 hours long.
    end = datetime.combine(day + timedelta(days=1), time(0), tz).astimezone(UTC)
    return start, end


def _ranges(slot_status: list[tuple[datetime, str]]) -> list[dict]:
    """Merge consecutive same-status slots into {start, end, status} ranges."""
    out: list[dict] = []
    for start, status in slot_status:
        end = start + SLOT
        if out and out[-1]["status"] == status and out[-1]["end"] == start:
            out[-1]["end"] = end
        else:
            out.append({"start": start, "end": end, "status": status})
    return [{**r, "start": r["start"].isoformat(), "end": r["end"].isoformat()} for r in out]


async def build(session: AsyncSession, redis: Redis | None, floor_id: int, day: date) -> dict:
    floor = await catalog.get_floor(session, floor_id, with_seats=True)
    start, end = day_bounds(day)
    slots = slot_starts(start, end)

    booked = {
        (row.seat_id, row.slot_start)
        for row in await session.execute(
            select(ReservationSlot.seat_id, ReservationSlot.slot_start)
            .join(Seat, Seat.id == ReservationSlot.seat_id)
            .where(
                Seat.floor_id == floor_id,
                ReservationSlot.slot_start >= start,
                ReservationSlot.slot_start < end,
            )
        )
    }

    held: set[tuple[int, datetime]] = set()
    degraded = redis is None
    if redis is not None and floor.seats:
        pairs = [(seat.id, s) for seat in floor.seats for s in slots]
        try:
            values = await redis.mget([holds.slot_key(seat_id, s) for seat_id, s in pairs])
            held = {pair for pair, v in zip(pairs, values, strict=True) if v is not None}
        except RedisError as exc:
            logger.warning("seat map built without holds (redis unavailable): %s", exc)
            degraded = True

    seats = []
    for seat in floor.seats:
        statuses = []
        for s in slots:
            if (seat.id, s) in booked:
                statuses.append((s, "booked"))
            elif (seat.id, s) in held:
                statuses.append((s, "held"))
        seats.append(
            {
                "id": seat.id,
                "label": seat.label,
                "x": seat.x,
                "y": seat.y,
                "has_outlet": seat.has_outlet,
                "is_window": seat.is_window,
                "is_quiet_zone": seat.is_quiet_zone,
                "busy": _ranges(statuses),
            }
        )
    return {
        "floor_id": floor.id,
        "library_id": floor.library_id,
        "name": floor.name,
        "date": day.isoformat(),
        "day_start": start.isoformat(),
        "day_end": end.isoformat(),
        "generated_at": clock.utcnow().isoformat(),
        "degraded": degraded,
        "seats": seats,
    }


async def get(session: AsyncSession, redis: Redis, floor_id: int, day: date) -> tuple[str, bool]:
    """Return (json, cache_hit)."""
    try:
        version = await redis.get(version_key(floor_id)) or "0"
        key = f"seatmap:{floor_id}:{day.isoformat()}:{version}"
        cached = await redis.get(key)
    except RedisError:
        # No cache, no holds: serve bookings straight from Postgres.
        return json.dumps(await build(session, None, floor_id, day)), False
    if cached is not None:
        return cached, True

    # Single flight per process: concurrent misses for the same key share one build.
    pending = _inflight.get(key)
    if pending is not None:
        try:
            return await asyncio.shield(pending), False
        except asyncio.CancelledError:
            task = asyncio.current_task()
            if not pending.cancelled() or (task is not None and task.cancelling()):
                raise
            # The builder's own request was cancelled (client went away);
            # build it ourselves instead of failing this request.
    return await _build_and_cache(session, redis, floor_id, day, key), False


async def _build_and_cache(
    session: AsyncSession, redis: Redis, floor_id: int, day: date, key: str
) -> str:
    future: asyncio.Future = asyncio.get_running_loop().create_future()
    _inflight[key] = future
    try:
        body = json.dumps(await build(session, redis, floor_id, day))
        try:
            await redis.set(key, body, ex=get_settings().seat_map_cache_seconds)
        except RedisError as exc:
            logger.warning("could not cache seat map: %s", exc)
        future.set_result(body)
        return body
    except asyncio.CancelledError:
        future.cancel()
        raise
    except Exception as exc:
        future.set_exception(exc)
        future.exception()  # mark retrieved: no "never retrieved" warning if nobody waited
        raise
    finally:
        if _inflight.get(key) is future:
            del _inflight[key]
