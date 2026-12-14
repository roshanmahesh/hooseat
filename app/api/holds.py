from fastapi import APIRouter, Depends, Response, status
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, limit_holds, limit_reads
from app.core.db import get_session
from app.core.redis import get_redis
from app.models import User
from app.schemas.bookings import HoldCreate, HoldOut
from app.services import holds

router = APIRouter(prefix="/holds", tags=["holds"])


def _out(hold: holds.Hold) -> HoldOut:
    return HoldOut(
        hold_id=hold.hold_id,
        hold_token=hold.token(),
        seat_id=hold.seat_id,
        floor_id=hold.floor_id,
        slot_start=hold.slot_start,
        slot_end=hold.slot_end,
        expires_at=hold.expires_at,
    )


@router.post(
    "",
    response_model=HoldOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(limit_holds)],
)
async def create_hold(
    body: HoldCreate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Redis = Depends(get_redis),
) -> HoldOut:
    hold = await holds.create_hold(session, redis, user, body.seat_id, body.slot_start, body.slot_end)
    return _out(hold)


@router.get("/current", response_model=HoldOut, dependencies=[Depends(limit_reads)])
async def current_hold(
    user: User = Depends(get_current_user), redis: Redis = Depends(get_redis)
) -> HoldOut:
    return _out(await holds.get_current_hold(redis, user))


@router.delete(
    "/{hold_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(limit_holds)]
)
async def release_hold(
    hold_id: str, user: User = Depends(get_current_user), redis: Redis = Depends(get_redis)
) -> Response:
    await holds.release_hold(redis, user, hold_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
