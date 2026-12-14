from datetime import date

from fastapi import APIRouter, Depends, Response
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import limit_reads
from app.core.db import get_session
from app.core.redis import get_redis
from app.schemas.catalog import FloorDetail, LibraryOut
from app.services import catalog, seatmap

router = APIRouter(tags=["catalog"], dependencies=[Depends(limit_reads)])


@router.get("/libraries", response_model=list[LibraryOut])
async def list_libraries(session: AsyncSession = Depends(get_session)) -> list[LibraryOut]:
    return [LibraryOut.model_validate(lib) for lib in await catalog.list_libraries(session)]


@router.get("/libraries/{library_id}", response_model=LibraryOut)
async def get_library(library_id: int, session: AsyncSession = Depends(get_session)) -> LibraryOut:
    return LibraryOut.model_validate(await catalog.get_library(session, library_id))


@router.get("/floors/{floor_id}", response_model=FloorDetail)
async def get_floor(floor_id: int, session: AsyncSession = Depends(get_session)) -> FloorDetail:
    return FloorDetail.model_validate(await catalog.get_floor(session, floor_id, with_seats=True))


@router.get("/floors/{floor_id}/seatmap")
async def get_seat_map(
    floor_id: int,
    day: date | None = None,
    session: AsyncSession = Depends(get_session),
    redis: Redis = Depends(get_redis),
) -> Response:
    """Every seat on the floor with its busy ranges for one campus day.

    `busy` lists held and booked ranges; anything not listed is free. The
    body is served straight from the Redis cache as pre-rendered JSON
    (X-Cache: HIT) so hot reads skip both Postgres and re-serialization.
    """
    body, hit = await seatmap.get(session, redis, floor_id, day or seatmap.today())
    return Response(
        content=body,
        media_type="application/json",
        headers={"X-Cache": "HIT" if hit else "MISS", "Cache-Control": "no-store"},
    )
