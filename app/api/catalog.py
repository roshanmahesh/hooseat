from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import limit_reads
from app.core.db import get_session
from app.schemas.catalog import FloorDetail, LibraryOut
from app.services import catalog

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
