"""Libraries, floors and seats: public reads and admin management."""

from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.errors import Conflict, NotFound
from app.models import Floor, Library, Seat


async def _commit(session: AsyncSession, what: str) -> None:
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        text = str(exc.orig)
        if "fk_reservation" in text and "seats" in text:
            # FK is RESTRICT on purpose: a seat with booking history is
            # retired (edited), not deleted, so the history stays intact.
            raise Conflict("has_bookings", f"This {what} has booking history and can't be deleted.") from exc
        raise Conflict("duplicate", f"A {what} with those details already exists.") from exc


async def list_libraries(session: AsyncSession) -> list[Library]:
    return list(
        await session.scalars(
            select(Library).options(selectinload(Library.floors)).order_by(Library.name)
        )
    )


async def get_library(session: AsyncSession, library_id: int) -> Library:
    library = await session.scalar(
        select(Library).where(Library.id == library_id).options(selectinload(Library.floors))
    )
    if library is None:
        raise NotFound("library_not_found", "Library not found.")
    return library


async def get_floor(session: AsyncSession, floor_id: int, with_seats: bool = False) -> Floor:
    query = select(Floor).where(Floor.id == floor_id)
    if with_seats:
        query = query.options(selectinload(Floor.seats))
    floor = await session.scalar(query)
    if floor is None:
        raise NotFound("floor_not_found", "Floor not found.")
    return floor


async def get_seat(session: AsyncSession, seat_id: int) -> Seat:
    seat = await session.get(Seat, seat_id)
    if seat is None:
        raise NotFound("seat_not_found", "Seat not found.")
    return seat


def _apply(obj: Any, changes: dict[str, Any]) -> None:
    for field, value in changes.items():
        setattr(obj, field, value)


async def create_library(session: AsyncSession, data: dict) -> Library:
    library = Library(**data)
    session.add(library)
    await _commit(session, "library")
    return await get_library(session, library.id)


async def update_library(session: AsyncSession, library_id: int, changes: dict) -> Library:
    library = await get_library(session, library_id)
    _apply(library, changes)
    await _commit(session, "library")
    return await get_library(session, library_id)


async def delete_library(session: AsyncSession, library_id: int) -> None:
    await session.delete(await get_library(session, library_id))
    await _commit(session, "library")


async def create_floor(session: AsyncSession, library_id: int, data: dict) -> Floor:
    await get_library(session, library_id)
    floor = Floor(library_id=library_id, **data)
    session.add(floor)
    await _commit(session, "floor")
    return floor


async def update_floor(session: AsyncSession, floor_id: int, changes: dict) -> Floor:
    floor = await get_floor(session, floor_id)
    _apply(floor, changes)
    await _commit(session, "floor")
    return floor


async def delete_floor(session: AsyncSession, floor_id: int) -> None:
    await session.delete(await get_floor(session, floor_id))
    await _commit(session, "floor")


async def create_seat(session: AsyncSession, floor_id: int, data: dict) -> Seat:
    await get_floor(session, floor_id)
    seat = Seat(floor_id=floor_id, **data)
    session.add(seat)
    await _commit(session, "seat")
    await session.refresh(seat)
    return seat


async def update_seat(session: AsyncSession, seat_id: int, changes: dict) -> Seat:
    seat = await get_seat(session, seat_id)
    _apply(seat, changes)
    await _commit(session, "seat")
    return seat


async def delete_seat(session: AsyncSession, seat_id: int) -> int:
    seat = await get_seat(session, seat_id)
    floor_id = seat.floor_id
    await session.delete(seat)
    await _commit(session, "seat")
    return floor_id


async def seat_locations(session: AsyncSession, seat_ids: set[int]) -> dict[int, dict[str, Any]]:
    """Seat label plus floor and library names for each seat, in one query.

    Lets a booking say *where* it is ("Clemons Library, Level 2, seat 2A3")
    without the client fetching every floor to find the seat.
    """
    if not seat_ids:
        return {}
    rows = await session.execute(
        select(
            Seat.id, Seat.label, Floor.id, Floor.name, Library.id, Library.name
        )
        .join(Floor, Seat.floor_id == Floor.id)
        .join(Library, Floor.library_id == Library.id)
        .where(Seat.id.in_(seat_ids))
    )
    return {
        seat_id: {
            "id": seat_id,
            "label": label,
            "floor_id": floor_id,
            "floor_name": floor_name,
            "library_id": library_id,
            "library_name": library_name,
        }
        for seat_id, label, floor_id, floor_name, library_id, library_name in rows
    }
