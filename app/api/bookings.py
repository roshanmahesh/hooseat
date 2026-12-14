from fastapi import APIRouter, Depends, Header, Response, status
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, limit_confirms, limit_reads
from app.core.db import get_session
from app.core.redis import get_redis
from app.models import User
from app.schemas.bookings import BookingConfirm, BookingOut
from app.services import bookings

router = APIRouter(prefix="/bookings", tags=["bookings"])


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
    return BookingOut.model_validate(reservation)


@router.get("", response_model=list[BookingOut], dependencies=[Depends(limit_reads)])
async def list_bookings(
    user: User = Depends(get_current_user), session: AsyncSession = Depends(get_session)
) -> list[BookingOut]:
    return [BookingOut.model_validate(r) for r in await bookings.list_for_user(session, user)]


@router.get("/{booking_id}", response_model=BookingOut, dependencies=[Depends(limit_reads)])
async def get_booking(
    booking_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> BookingOut:
    return BookingOut.model_validate(await bookings.get_for_user(session, user, booking_id))


@router.post(
    "/{booking_id}/cancel", response_model=BookingOut, dependencies=[Depends(limit_confirms)]
)
async def cancel_booking(
    booking_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Redis = Depends(get_redis),
) -> BookingOut:
    return BookingOut.model_validate(await bookings.cancel(session, redis, user, booking_id))
