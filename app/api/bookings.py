from fastapi import APIRouter, Depends, Header, Response, status
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, limit_confirms, limit_reads
from app.core.db import get_session
from app.core.redis import get_redis
from app.models import Reservation, User
from app.schemas.bookings import BookingConfirm, BookingLocation, BookingOut
from app.services import bookings, catalog

router = APIRouter(prefix="/bookings", tags=["bookings"])


async def _out(session: AsyncSession, reservations: list[Reservation]) -> list[BookingOut]:
    locations = await catalog.seat_locations(session, {r.seat_id for r in reservations})
    out = []
    for r in reservations:
        booking = BookingOut.model_validate(r)
        if (location := locations.get(r.seat_id)) is not None:
            booking.location = BookingLocation.model_validate(location)
        out.append(booking)
    return out


@router.post(
    "",
    response_model=BookingOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(limit_confirms)],
)
async def confirm_booking(
    body: BookingConfirm,
    response: Response,
    idempotency_key: str = Header(alias="Idempotency-Key"),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Redis = Depends(get_redis),
) -> BookingOut:
    """Confirm a hold. Retrying with the same Idempotency-Key returns the
    original booking (same status code and body) instead of creating another;
    the Idempotent-Replayed header tells the two apart."""
    reservation, created = await bookings.confirm(
        session, redis, user, body.hold_token, idempotency_key
    )
    response.headers["Idempotent-Replayed"] = "false" if created else "true"
    return (await _out(session, [reservation]))[0]


@router.get("", response_model=list[BookingOut], dependencies=[Depends(limit_reads)])
async def list_bookings(
    user: User = Depends(get_current_user), session: AsyncSession = Depends(get_session)
) -> list[BookingOut]:
    return await _out(session, await bookings.list_for_user(session, user))


@router.get("/{booking_id}", response_model=BookingOut, dependencies=[Depends(limit_reads)])
async def get_booking(
    booking_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> BookingOut:
    return (await _out(session, [await bookings.get_for_user(session, user, booking_id)]))[0]


@router.post(
    "/{booking_id}/cancel", response_model=BookingOut, dependencies=[Depends(limit_confirms)]
)
async def cancel_booking(
    booking_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Redis = Depends(get_redis),
) -> BookingOut:
    return (await _out(session, [await bookings.cancel(session, redis, user, booking_id)]))[0]
