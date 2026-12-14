"""Confirming holds into bookings, cancelling, and listing.

How double-booking is prevented, in layers:
  1. Redis hold (holds.py): only one user can hold a slot at a time.
  2. Confirm re-checks the hold is still theirs in Redis.
  3. Postgres UNIQUE(seat_id, slot_start) on reservation_slots: the final
     guard. Even if Redis lost data, raced, or is down, two CONFIRMED bookings
     can never share a slot, because the second INSERT fails.
"""

import logging
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import clock
from app.core.errors import BadRequest, Conflict, Gone, NotFound
from app.core.security import InvalidToken, decode_token
from app.models import Reservation, ReservationSlot, ReservationStatus, Seat, User
from app.services import events, holds
from app.services.slots import slot_starts

logger = logging.getLogger(__name__)

MAX_IDEMPOTENCY_KEY_LENGTH = 255


def _hold_from_token(token: str, user: User) -> holds.Hold:
    try:
        # Expiry is checked separately so a replay of an already-confirmed
        # request still succeeds after the hold token has expired.
        claims = decode_token(token, "hold", verify_exp=False)
    except InvalidToken as exc:
        raise BadRequest("invalid_hold_token", "Hold token is invalid.") from exc
    hold = holds.Hold.from_token_claims(claims)
    if hold.user_id != user.id:
        # Only the holder can confirm. 404, not 403: don't confirm it exists.
        raise NotFound("hold_not_found", "Hold not found.")
    return hold


async def _by_idempotency_key(session: AsyncSession, user_id: int, key: str) -> Reservation | None:
    return await session.scalar(
        select(Reservation).where(
            Reservation.user_id == user_id, Reservation.idempotency_key == key
        )
    )


def _replay(existing: Reservation, hold: holds.Hold) -> Reservation:
    # Same key, different request: refusing is safer than guessing which
    # booking the client meant.
    if existing.hold_id != hold.hold_id:
        raise BadRequest(
            "idempotency_key_reused",
            "This Idempotency-Key was already used for a different hold.",
        )
    return existing


async def confirm(
    session: AsyncSession, redis: Redis, user: User, hold_token: str, idempotency_key: str
) -> tuple[Reservation, bool]:
    """Turn a hold into a CONFIRMED booking. Returns (reservation, created).

    created=False means this was a replay of an earlier confirm with the same
    Idempotency-Key, and the original booking is returned unchanged.
    """
    if not idempotency_key or len(idempotency_key) > MAX_IDEMPOTENCY_KEY_LENGTH:
        raise BadRequest(
            "invalid_idempotency_key",
            f"Idempotency-Key header is required (max {MAX_IDEMPOTENCY_KEY_LENGTH} chars).",
        )
    hold = _hold_from_token(hold_token, user)
    # Plain int: a rollback below expires ORM objects, `user` included.
    user_id = user.id

    # Fast path for retries: the booking already exists.
    existing = await _by_idempotency_key(session, user_id, idempotency_key)
    if existing is not None:
        return _replay(existing, hold), False

    now = clock.utcnow()
    if hold.expires_at <= now:
        raise Gone("hold_expired", "Your hold expired. Please choose a seat again.")

    # Is the hold still ours in Redis? It may have expired and been taken by
    # someone else, who now owns the slot keys.
    #
    # Tradeoff, Redis down: we FAIL OPEN here. The signed token already proves
    # this user was granted the hold and that it hasn't expired, and Postgres
    # will reject the insert if anyone else booked these slots. Failing closed
    # would turn a Redis outage into "nobody can book" even though the data
    # needed for correctness lives in Postgres.
    try:
        owned = await holds.hold_is_owned(redis, hold)
    except RedisError as exc:
        logger.warning("redis unavailable at confirm, relying on Postgres guard: %s", exc)
        owned = True
    if not owned:
        # Not ours any more. One benign cause: a concurrent duplicate of this
        # very request already confirmed and released the hold between our
        # first lookup and now. That must still be answered as a replay.
        existing = await _by_idempotency_key(session, user_id, idempotency_key)
        if existing is not None:
            return _replay(existing, hold), False
        if await session.scalar(select(Reservation.id).where(Reservation.hold_id == hold.hold_id)):
            raise Conflict("hold_already_confirmed", "This hold was already confirmed.")
        raise Gone("hold_expired", "Your hold expired. Please choose a seat again.")

    try:
        # Serialize this user's confirms with a row lock on their user row.
        # Without it, two confirms for two different holds could both see "no
        # active booking" and both insert: the 1-active-booking rule has no
        # unique constraint to fall back on (it depends on time), so the lock
        # is what enforces it. The lock is per user, so it never slows down
        # other users; contention between users is handled by the slot
        # constraint instead.
        await session.execute(select(User.id).where(User.id == user_id).with_for_update())

        # Re-check under the lock: a concurrent request with the same key may
        # have committed while we waited. READ COMMITTED means each statement
        # sees rows committed before it started, so this sees that commit.
        existing = await _by_idempotency_key(session, user_id, idempotency_key)
        if existing is not None:
            # Commit, not rollback: nothing was written, and rollback would
            # expire `existing`, forcing a lazy reload outside the async context.
            await session.commit()
            return _replay(existing, hold), False
        if await session.scalar(select(Reservation.id).where(Reservation.hold_id == hold.hold_id)):
            raise Conflict("hold_already_confirmed", "This hold was already confirmed.")
        if await holds.has_active_booking(session, user_id, now):
            raise Conflict("active_booking_exists", "You already have an active booking.")

        reservation = Reservation(
            user_id=user_id,
            seat_id=hold.seat_id,
            slot_start=hold.slot_start,
            slot_end=hold.slot_end,
            status=ReservationStatus.CONFIRMED,
            idempotency_key=idempotency_key,
            hold_id=hold.hold_id,
            slots=[
                ReservationSlot(seat_id=hold.seat_id, slot_start=s)
                for s in slot_starts(hold.slot_start, hold.slot_end)
            ],
        )
        session.add(reservation)
        # Reservation and all its slot rows commit together or not at all.
        await session.commit()
        await session.refresh(reservation)  # load server defaults (created_at)
    except IntegrityError as exc:
        await session.rollback()
        if "uq_reservation_slots_seat_id_slot_start" in str(exc):
            logger.warning(
                "double-booking blocked by postgres seat=%s start=%s user=%s",
                hold.seat_id, hold.slot_start.isoformat(), user_id,
            )
            raise Conflict(
                "seat_unavailable", "Someone else booked this seat first."
            ) from exc
        if "uq_reservations_user_id_idempotency_key" in str(exc):
            existing = await _by_idempotency_key(session, user_id, idempotency_key)
            if existing is not None:
                return _replay(existing, hold), False
        if "uq_reservations_hold_id" in str(exc):
            raise Gone("hold_expired", "Your hold expired. Please choose a seat again.") from exc
        raise
    except Exception:
        await session.rollback()
        raise

    logger.info(
        "booking confirmed id=%s user=%s seat=%s %s-%s",
        reservation.id, user_id, hold.seat_id,
        hold.slot_start.isoformat(), hold.slot_end.isoformat(),
    )
    # Release only after commit (see the ordering note in holds.create_hold).
    # Best effort: if Redis is down the keys expire on their own, and the slot
    # rows now block anyone else anyway.
    try:
        await holds.release_keys(redis, hold)
    except RedisError as exc:
        logger.warning("could not release hold %s after confirm: %s", hold.hold_id, exc)
    await events.seat_changed(
        redis, hold.floor_id, hold.seat_id, hold.slot_start, hold.slot_end, "booked"
    )
    return reservation, True


async def get_for_user(session: AsyncSession, user: User, reservation_id: int) -> Reservation:
    reservation = await session.get(Reservation, reservation_id)
    if reservation is None or reservation.user_id != user.id:
        raise NotFound("booking_not_found", "Booking not found.")
    return reservation


async def list_for_user(session: AsyncSession, user: User) -> list[Reservation]:
    result = await session.scalars(
        select(Reservation)
        .where(
            Reservation.user_id == user.id,
            Reservation.status != ReservationStatus.EXPIRED,
        )
        .order_by(Reservation.slot_start.desc())
    )
    return list(result)


async def cancel(
    session: AsyncSession, redis: Redis, user: User, reservation_id: int
) -> Reservation:
    """Cancel a booking and free its slots. Cancelling twice is a no-op."""
    # FOR UPDATE so a concurrent cancel (double click) waits and then sees
    # CANCELLED, instead of both deleting and both publishing.
    reservation = await session.scalar(
        select(Reservation).where(Reservation.id == reservation_id).with_for_update()
    )
    if reservation is None or reservation.user_id != user.id:
        await session.rollback()
        raise NotFound("booking_not_found", "Booking not found.")
    if reservation.status == ReservationStatus.CANCELLED:
        await session.commit()  # release the row lock; keeps `reservation` loaded
        return reservation
    now = clock.utcnow()
    if reservation.status != ReservationStatus.CONFIRMED or reservation.slot_end <= now:
        await session.rollback()
        raise Conflict("not_cancellable", "Only upcoming or in-progress bookings can be cancelled.")

    reservation.status = ReservationStatus.CANCELLED
    reservation.cancelled_at = now
    # Deleting the slot rows is what frees the seat; the reservation row stays
    # as history. Same transaction, so the seat is never "cancelled but taken".
    await session.execute(
        delete(ReservationSlot).where(ReservationSlot.reservation_id == reservation.id)
    )
    await session.commit()
    logger.info("booking cancelled id=%s user=%s", reservation.id, user.id)

    floor_id = await session.scalar(select(Seat.floor_id).where(Seat.id == reservation.seat_id))
    await events.seat_changed(
        redis, floor_id, reservation.seat_id, reservation.slot_start, reservation.slot_end, "free"
    )
    return reservation
