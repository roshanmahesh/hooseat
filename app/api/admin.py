"""Admin-only management of libraries, floors and seats, plus metrics."""

from fastapi import APIRouter, Depends, Response, status
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_admin
from app.core.db import get_session
from app.core.redis import get_redis
from app.schemas.bookings import HoldMetrics
from app.schemas.catalog import (
    FloorCreate,
    FloorOut,
    FloorUpdate,
    LibraryCreate,
    LibraryOut,
    LibraryUpdate,
    SeatCreate,
    SeatOut,
    SeatUpdate,
)
from app.services import catalog, events, holds

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin)])

NO_CONTENT = status.HTTP_204_NO_CONTENT


@router.post("/libraries", response_model=LibraryOut, status_code=status.HTTP_201_CREATED)
async def create_library(body: LibraryCreate, session: AsyncSession = Depends(get_session)):
    return LibraryOut.model_validate(await catalog.create_library(session, body.model_dump()))


@router.patch("/libraries/{library_id}", response_model=LibraryOut)
async def update_library(
    library_id: int, body: LibraryUpdate, session: AsyncSession = Depends(get_session)
):
    changes = body.model_dump(exclude_unset=True)
    return LibraryOut.model_validate(await catalog.update_library(session, library_id, changes))


@router.delete("/libraries/{library_id}", status_code=NO_CONTENT)
async def delete_library(library_id: int, session: AsyncSession = Depends(get_session)):
    await catalog.delete_library(session, library_id)
    return Response(status_code=NO_CONTENT)


@router.post(
    "/libraries/{library_id}/floors", response_model=FloorOut, status_code=status.HTTP_201_CREATED
)
async def create_floor(
    library_id: int, body: FloorCreate, session: AsyncSession = Depends(get_session)
):
    return FloorOut.model_validate(await catalog.create_floor(session, library_id, body.model_dump()))


@router.patch("/floors/{floor_id}", response_model=FloorOut)
async def update_floor(
    floor_id: int,
    body: FloorUpdate,
    session: AsyncSession = Depends(get_session),
    redis: Redis = Depends(get_redis),
):
    changes = body.model_dump(exclude_unset=True)
    floor = await catalog.update_floor(session, floor_id, changes)
    await events.floor_changed(redis, floor_id)
    return FloorOut.model_validate(floor)


@router.delete("/floors/{floor_id}", status_code=NO_CONTENT)
async def delete_floor(floor_id: int, session: AsyncSession = Depends(get_session)):
    await catalog.delete_floor(session, floor_id)
    return Response(status_code=NO_CONTENT)


# Seat layout changes invalidate that floor's cached maps and tell live
# clients to refetch.
@router.post("/floors/{floor_id}/seats", response_model=SeatOut, status_code=status.HTTP_201_CREATED)
async def create_seat(
    floor_id: int,
    body: SeatCreate,
    session: AsyncSession = Depends(get_session),
    redis: Redis = Depends(get_redis),
):
    seat = await catalog.create_seat(session, floor_id, body.model_dump())
    await events.floor_changed(redis, floor_id)
    return SeatOut.model_validate(seat)


@router.patch("/seats/{seat_id}", response_model=SeatOut)
async def update_seat(
    seat_id: int,
    body: SeatUpdate,
    session: AsyncSession = Depends(get_session),
    redis: Redis = Depends(get_redis),
):
    changes = body.model_dump(exclude_unset=True)
    seat = await catalog.update_seat(session, seat_id, changes)
    await events.floor_changed(redis, seat.floor_id)
    return SeatOut.model_validate(seat)


@router.delete("/seats/{seat_id}", status_code=NO_CONTENT)
async def delete_seat(
    seat_id: int,
    session: AsyncSession = Depends(get_session),
    redis: Redis = Depends(get_redis),
):
    floor_id = await catalog.delete_seat(session, seat_id)
    await events.floor_changed(redis, floor_id)
    return Response(status_code=NO_CONTENT)


@router.get("/metrics", response_model=HoldMetrics)
async def metrics(redis: Redis = Depends(get_redis)) -> HoldMetrics:
    return HoldMetrics(holds_expired=await holds.expired_count(redis))
