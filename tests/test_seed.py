from sqlalchemy import func, select

from app.models import Floor, Library, Seat
from app.seed import seed


async def _counts(session):
    return tuple(
        [
            await session.scalar(select(func.count()).select_from(model))
            for model in (Library, Floor, Seat)
        ]
    )


async def test_seed_creates_sample_library(session):
    await seed(session)

    assert await _counts(session) == (1, 2, 20)
    labels = (await session.scalars(select(Seat.label).order_by(Seat.label))).all()
    assert len(set(labels)) == 20
    assert await session.scalar(select(func.count()).where(Seat.has_outlet)) > 0
    assert await session.scalar(select(func.count()).where(Seat.is_window)) > 0
    assert await session.scalar(select(func.count()).where(Seat.is_quiet_zone)) == 10


async def test_seed_is_idempotent(session):
    await seed(session)
    await seed(session)

    assert await _counts(session) == (1, 2, 20)
