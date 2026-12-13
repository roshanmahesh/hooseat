"""Seed sample data: one library, two floors, 20 seats.

Run with: docker compose exec api python -m app.seed
Safe to run repeatedly; it does nothing if the sample library already exists.
"""

import asyncio

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import SessionLocal, engine
from app.models import Floor, Library, Seat

LIBRARY_NAME = "Clemons Library"
SEATS_PER_FLOOR = 10
SEATS_PER_ROW = 5


def _seats_for_floor(level: int) -> list[Seat]:
    seats = []
    for i in range(SEATS_PER_FLOOR):
        row, col = divmod(i, SEATS_PER_ROW)
        seats.append(
            Seat(
                label=f"{level}{chr(ord('A') + row)}{col + 1}",
                x=col,
                y=row,
                # Row A sits along the windows; every other seat has an outlet;
                # the upper floor is the quiet floor.
                is_window=row == 0,
                has_outlet=col % 2 == 0,
                is_quiet_zone=level == 3,
            )
        )
    return seats


async def seed(session: AsyncSession) -> Library:
    existing = await session.scalar(select(Library).where(Library.name == LIBRARY_NAME))
    if existing is not None:
        return existing

    library = Library(
        name=LIBRARY_NAME,
        address="164 McCormick Rd, Charlottesville, VA 22903",
        floors=[
            Floor(name="Level 2", level=2, seats=_seats_for_floor(2)),
            Floor(name="Level 3 (Quiet)", level=3, seats=_seats_for_floor(3)),
        ],
    )
    session.add(library)
    await session.commit()
    return library


async def main() -> None:
    async with SessionLocal() as session:
        library = await seed(session)
        print(f"Seeded {library.name} (id={library.id})")
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
