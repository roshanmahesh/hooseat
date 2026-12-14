"""Seat holds: short-lived Redis locks on every 30-minute slot of a booking.

Why Redis for holds: thousands of students click the same seat when a slot
opens. A Redis SET NX takes microseconds and never touches Postgres, so the
losers are turned away cheaply and the database only sees the winners. Redis is
not the correctness guarantee, though: the Postgres UNIQUE(seat_id, slot_start)
on reservation_slots is. Holds exist to keep contention off Postgres and to give
the winner a 5-minute window to confirm.

Key layout (non-clustered Redis; see ACQUIRE_LUA for why that matters):
    hold:{seat_id}:{slot_epoch}   -> hold_id     one per slot, PX = hold TTL
    userhold:{user_id}            -> hold_id     at most one open hold per user
    holdmeta:{hold_id}            -> hash        who/what/when, for release & sweeper
    holds:expiring                -> zset        hold_id scored by expiry (epoch s)
    metrics:holds_expired         -> counter
"""

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import exists, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core import clock
from app.core.config import get_settings
from app.core.errors import Conflict, NotFound, ServiceUnavailable
from app.core.security import encode_token
from app.models import Reservation, ReservationSlot, ReservationStatus, Seat, User
from app.services import events
from app.services.slots import SLOT, validate_range

logger = logging.getLogger(__name__)

EXPIRY_ZSET = "holds:expiring"
EXPIRED_COUNTER = "metrics:holds_expired"
# Metadata outlives the slot keys so the sweeper can still read who held what
# after the hold itself has expired.
META_EXTRA_TTL_SECONDS = 3600


def slot_key(seat_id: int, slot_start: datetime) -> str:
    return f"hold:{seat_id}:{int(slot_start.timestamp())}"


def user_hold_key(user_id: int) -> str:
    return f"userhold:{user_id}"


def meta_key(hold_id: str) -> str:
    return f"holdmeta:{hold_id}"


# Atomically: refuse if the user already holds something or if ANY slot in the
# block is taken; otherwise take every slot plus the bookkeeping keys.
#
# Why Lua rather than SET NX per key: a multi-slot hold must be all-or-nothing.
# With separate SET NX calls, two users wanting overlapping blocks (10:00-12:00
# and 11:00-13:00) could each grab part of the other's range, then both have to
# roll back: a livelock under load, and a window where seats look held by
# nobody's real hold. Redis runs a script without interleaving any other
# command, so check-then-set inside it is race-free.
#
# Tradeoff: every key a script touches must live on one node. That holds for a
# single ElastiCache node (what we deploy). Moving to Redis Cluster would need
# hash tags so a seat's slot keys co-locate, and the per-user key moved out.
ACQUIRE_LUA = """
-- KEYS: [1]=userhold [2]=holdmeta [3]=expiry zset [4..]=slot keys
-- ARGV: [1]=hold_id [2]=ttl_ms [3]=meta_ttl_ms [4]=expires_at_epoch_s [5..]=meta field/value pairs
local current = redis.call('GET', KEYS[1])
if current then
  return {'user_has_hold', current}
end
for i = 4, #KEYS do
  if redis.call('EXISTS', KEYS[i]) == 1 then
    return {'slot_taken', KEYS[i]}
  end
end
for i = 4, #KEYS do
  redis.call('SET', KEYS[i], ARGV[1], 'PX', ARGV[2])
end
redis.call('SET', KEYS[1], ARGV[1], 'PX', ARGV[2])
redis.call('HSET', KEYS[2], unpack(ARGV, 5))
redis.call('PEXPIRE', KEYS[2], ARGV[3])
redis.call('ZADD', KEYS[3], ARGV[4], ARGV[1])
return {'ok'}
"""

# Delete only keys this hold still owns. A slot key whose value is another
# hold_id belongs to someone who acquired it after ours expired; deleting it
# blindly would silently free their seat.
RELEASE_LUA = """
-- KEYS: [1]=userhold [2]=holdmeta [3]=expiry zset [4..]=slot keys; ARGV: [1]=hold_id
for i = 4, #KEYS do
  if redis.call('GET', KEYS[i]) == ARGV[1] then
    redis.call('DEL', KEYS[i])
  end
end
if redis.call('GET', KEYS[1]) == ARGV[1] then
  redis.call('DEL', KEYS[1])
end
redis.call('DEL', KEYS[2])
return redis.call('ZREM', KEYS[3], ARGV[1])
"""


@dataclass(frozen=True)
class Hold:
    hold_id: str
    user_id: int
    seat_id: int
    floor_id: int
    slot_start: datetime
    slot_end: datetime
    expires_at: datetime

    @property
    def slots(self) -> list[datetime]:
        out, t = [], self.slot_start
        while t < self.slot_end:
            out.append(t)
            t += SLOT
        return out

    def keys(self) -> list[str]:
        return [
            user_hold_key(self.user_id),
            meta_key(self.hold_id),
            EXPIRY_ZSET,
            *(slot_key(self.seat_id, s) for s in self.slots),
        ]

    def to_meta(self) -> dict[str, str]:
        return {
            "hold_id": self.hold_id,
            "user_id": str(self.user_id),
            "seat_id": str(self.seat_id),
            "floor_id": str(self.floor_id),
            "slot_start": str(int(self.slot_start.timestamp())),
            "slot_end": str(int(self.slot_end.timestamp())),
            "expires_at": str(self.expires_at.timestamp()),
        }

    @classmethod
    def from_meta(cls, meta: dict[str, str]) -> "Hold":
        return cls(
            hold_id=meta["hold_id"],
            user_id=int(meta["user_id"]),
            seat_id=int(meta["seat_id"]),
            floor_id=int(meta["floor_id"]),
            slot_start=datetime.fromtimestamp(int(meta["slot_start"]), UTC),
            slot_end=datetime.fromtimestamp(int(meta["slot_end"]), UTC),
            expires_at=datetime.fromtimestamp(float(meta["expires_at"]), UTC),
        )

    def token(self) -> str:
        """A signed copy of the hold, required to confirm it.

        The token lets confirm work even when Redis is unreachable: the
        signature proves this user really was granted this hold, and the
        Postgres constraint still stops a double-booking. See bookings.confirm.
        """
        return encode_token(
            "hold",
            str(self.user_id),
            self.expires_at,
            jti=self.hold_id,
            seat_id=self.seat_id,
            floor_id=self.floor_id,
            slot_start=int(self.slot_start.timestamp()),
            slot_end=int(self.slot_end.timestamp()),
        )

    @classmethod
    def from_token_claims(cls, claims: dict) -> "Hold":
        return cls(
            hold_id=claims["jti"],
            user_id=int(claims["sub"]),
            seat_id=int(claims["seat_id"]),
            floor_id=int(claims["floor_id"]),
            slot_start=datetime.fromtimestamp(claims["slot_start"], UTC),
            slot_end=datetime.fromtimestamp(claims["slot_end"], UTC),
            expires_at=datetime.fromtimestamp(claims["exp"], UTC),
        )


async def has_active_booking(session: AsyncSession, user_id: int, now: datetime) -> bool:
    # "Active" = CONFIRMED and not yet over. Past bookings stay CONFIRMED;
    # time, not status, makes them past.
    return bool(
        await session.scalar(
            select(
                exists().where(
                    Reservation.user_id == user_id,
                    Reservation.status == ReservationStatus.CONFIRMED,
                    Reservation.slot_end > now,
                )
            )
        )
    )


async def _any_slot_booked(session: AsyncSession, seat_id: int, slots: list[datetime]) -> bool:
    return bool(
        await session.scalar(
            select(
                exists().where(
                    ReservationSlot.seat_id == seat_id,
                    ReservationSlot.slot_start.in_(slots),
                )
            )
        )
    )


async def create_hold(
    session: AsyncSession,
    redis: Redis,
    user: User,
    seat_id: int,
    slot_start: datetime,
    slot_end: datetime,
) -> Hold:
    now = clock.utcnow()
    slots = validate_range(slot_start, slot_end, now)
    slot_start, slot_end = slots[0], slots[-1] + timedelta(minutes=30)

    seat = await session.get(Seat, seat_id)
    if seat is None:
        raise NotFound("seat_not_found", "Seat not found.")
    # Cheap early exit; the authoritative check happens again at confirm time
    # under a row lock.
    if await has_active_booking(session, user.id, now):
        raise Conflict("active_booking_exists", "You already have an active booking.")

    settings = get_settings()
    ttl_ms = int(settings.hold_ttl_seconds * 1000)
    hold = Hold(
        hold_id=uuid.uuid4().hex,
        user_id=user.id,
        seat_id=seat.id,
        floor_id=seat.floor_id,
        slot_start=slot_start,
        slot_end=slot_end,
        expires_at=now + timedelta(milliseconds=ttl_ms),
    )
    meta_args = [x for pair in hold.to_meta().items() for x in pair]

    # Fail closed: without Redis we cannot hand out exclusive holds, and
    # letting everyone through would just move the stampede onto Postgres.
    try:
        result = await redis.register_script(ACQUIRE_LUA)(
            keys=hold.keys(),
            args=[
                hold.hold_id,
                ttl_ms,
                ttl_ms + META_EXTRA_TTL_SECONDS * 1000,
                hold.expires_at.timestamp(),
                *meta_args,
            ],
        )
    except RedisError as exc:
        logger.error("redis unavailable while creating hold: %s", exc)
        raise ServiceUnavailable(
            "holds_unavailable", "Holds are temporarily unavailable. Try again shortly."
        ) from exc

    if result[0] == "user_has_hold":
        raise Conflict(
            "user_has_hold", "You already hold a seat. Confirm or release it first."
        )
    if result[0] == "slot_taken":
        raise Conflict("seat_unavailable", "That seat is already held or booked for this time.")

    # Check Postgres AFTER taking the Redis keys, not before. Confirm releases
    # its hold only after its transaction commits, so once we own the keys any
    # earlier booking of these slots is already committed and visible here.
    # Checking first would leave a window: we read "free", the other user
    # commits and releases, then our Lua succeeds on a booked slot.
    if await _any_slot_booked(session, seat.id, slots):
        await release_keys(redis, hold)
        # A seat-map read in the last few ms may have cached this momentary
        # "held"; bump the version without announcing anything.
        await events.invalidate(redis, hold.floor_id)
        raise Conflict("seat_unavailable", "That seat is already held or booked for this time.")

    logger.info(
        "hold created hold_id=%s user=%s seat=%s %s-%s",
        hold.hold_id, user.id, seat.id, slot_start.isoformat(), slot_end.isoformat(),
    )
    await events.seat_changed(redis, hold.floor_id, hold.seat_id, slot_start, slot_end, "held")
    return hold


async def release_keys(redis: Redis, hold: Hold) -> bool:
    """Delete the hold's keys it still owns. Returns True if it was still open."""
    removed = await redis.register_script(RELEASE_LUA)(keys=hold.keys(), args=[hold.hold_id])
    return bool(removed)


async def get_hold(redis: Redis, hold_id: str) -> Hold | None:
    meta = await redis.hgetall(meta_key(hold_id))
    return Hold.from_meta(meta) if meta else None


async def get_current_hold(redis: Redis, user: User) -> Hold:
    try:
        hold_id = await redis.get(user_hold_key(user.id))
        hold = await get_hold(redis, hold_id) if hold_id else None
    except RedisError as exc:
        raise ServiceUnavailable("holds_unavailable", "Holds are temporarily unavailable.") from exc
    if hold is None:
        raise NotFound("hold_not_found", "You have no open hold.")
    return hold


async def release_hold(redis: Redis, user: User, hold_id: str) -> None:
    try:
        hold = await get_hold(redis, hold_id)
        # Same answer for "not yours" and "doesn't exist": don't reveal others' holds.
        if hold is None or hold.user_id != user.id or hold.expires_at <= clock.utcnow():
            raise NotFound("hold_not_found", "Hold not found or already expired.")
        await release_keys(redis, hold)
    except RedisError as exc:
        raise ServiceUnavailable("holds_unavailable", "Holds are temporarily unavailable.") from exc
    logger.info("hold released hold_id=%s user=%s", hold_id, user.id)
    await events.seat_changed(
        redis, hold.floor_id, hold.seat_id, hold.slot_start, hold.slot_end, "free"
    )


async def hold_is_owned(redis: Redis, hold: Hold) -> bool:
    """True if every slot key still points at this hold. MGET is atomic."""
    values = await redis.mget([slot_key(hold.seat_id, s) for s in hold.slots])
    return all(v == hold.hold_id for v in values)


async def sweep_expired_holds(
    redis: Redis, session_factory: async_sessionmaker, now: datetime | None = None
) -> int:
    """Record holds that expired without being confirmed. Returns how many.

    Redis TTLs already freed the seats; this is bookkeeping: a log line, a
    counter, an EXPIRED reservation row, and a seat-map update.

    Safe with many API instances running it at once: ZREM is the claim. Only
    the instance whose ZREM returns 1 processes a given hold, so each expiry is
    counted once. Confirm and release ZREM their hold too, so a hold that was
    used never shows up here.
    """
    now = now or clock.utcnow()
    cutoff = now.timestamp() - get_settings().hold_expiry_grace_seconds
    hold_ids = await redis.zrangebyscore(EXPIRY_ZSET, "-inf", cutoff, start=0, num=500)
    processed = 0
    for hold_id in hold_ids:
        if not await redis.zrem(EXPIRY_ZSET, hold_id):
            continue  # another instance (or a late confirm/release) got it
        meta = await redis.hgetall(meta_key(hold_id))
        await redis.delete(meta_key(hold_id))
        if not meta:
            continue
        hold = Hold.from_meta(meta)
        await redis.incr(EXPIRED_COUNTER)
        logger.info(
            "hold expired hold_id=%s user=%s seat=%s %s",
            hold.hold_id, hold.user_id, hold.seat_id, hold.slot_start.isoformat(),
        )
        async with session_factory() as session:
            # ON CONFLICT: if a confirm somehow landed for this hold, the
            # CONFIRMED row wins and we record nothing.
            await session.execute(
                pg_insert(Reservation)
                .values(
                    user_id=hold.user_id,
                    seat_id=hold.seat_id,
                    slot_start=hold.slot_start,
                    slot_end=hold.slot_end,
                    status=ReservationStatus.EXPIRED,
                    hold_id=hold.hold_id,
                )
                .on_conflict_do_nothing(index_elements=["hold_id"])
            )
            await session.commit()
        await events.seat_changed(
            redis, hold.floor_id, hold.seat_id, hold.slot_start, hold.slot_end, "free"
        )
        processed += 1
    return processed


async def expired_count(redis: Redis) -> int:
    return int(await redis.get(EXPIRED_COUNTER) or 0)
