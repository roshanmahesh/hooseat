"""Prepare the load test: one floor with 50 seats, 2,500 students, tokens.

Run inside the api container (it needs the app and the dev database):
    docker compose exec api python loadtests/setup_data.py

Idempotent: wipes any previous load-test library, users, bookings, and the
Redis keys they used, then recreates them.

Users get access tokens minted directly instead of logging in through the
API. Login is rate limited to 5/min per IP by design, and every simulated
user comes from the same load generator IP; 2,500 bcrypt verifications would
also measure password hashing rather than the booking path under test.
"""

import argparse
import asyncio
import json
import sys
from datetime import datetime, time, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import delete, insert, select  # noqa: E402

from app.core.db import SessionLocal, engine  # noqa: E402
from app.core.redis import close_redis, get_redis  # noqa: E402
from app.core.security import create_access_token, hash_password  # noqa: E402
from app.models import Floor, Library, Reservation, Seat, User  # noqa: E402
from app.services.seatmap import campus_tz, today  # noqa: E402

LIBRARY = "Load Test Library"
EMAIL_PREFIX = "loadtest"
COLUMNS = 10


async def reset(session) -> None:
    library = await session.scalar(select(Library).where(Library.name == LIBRARY))
    if library is not None:
        seat_ids = select(Seat.id).join(Floor).where(Floor.library_id == library.id)
        await session.execute(delete(Reservation).where(Reservation.seat_id.in_(seat_ids)))
        await session.delete(library)
    await session.execute(delete(User).where(User.email.like(f"{EMAIL_PREFIX}%@virginia.edu")))
    await session.commit()

    redis = get_redis()
    for pattern in ["ratelimit:*", "hold:*", "userhold:*", "holdmeta:*", "seatmap:*"]:
        async for key in redis.scan_iter(match=pattern, count=1000):
            await redis.delete(key)
    await redis.delete("holds:expiring", "metrics:holds_expired")


async def main(users: int, seats: int, out: Path) -> None:
    async with SessionLocal() as session:
        await reset(session)

        floor = Floor(
            name="Load Test Floor",
            level=1,
            seats=[
                Seat(label=f"L{i:03d}", x=i % COLUMNS, y=i // COLUMNS, has_outlet=i % 2 == 0)
                for i in range(seats)
            ],
        )
        session.add(Library(name=LIBRARY, floors=[floor]))
        await session.commit()

        # One hash shared by all load-test users: hashing 2,500 passwords at
        # cost 12 would take ~10 minutes and isn't what we're measuring.
        hashed = hash_password("loadtest-password")
        await session.execute(
            insert(User),
            [
                {"email": f"{EMAIL_PREFIX}{i:05d}@virginia.edu", "hashed_password": hashed}
                for i in range(users)
            ],
        )
        await session.commit()
        user_ids = (
            await session.scalars(
                select(User.id).where(User.email.like(f"{EMAIL_PREFIX}%")).order_by(User.id)
            )
        ).all()

    # Everyone races for the same 2-hour block tomorrow afternoon (campus time).
    day = today() + timedelta(days=1)
    start = datetime.combine(day, time(14, 0), campus_tz())
    end = start + timedelta(hours=2)

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(
            {
                "floor_id": floor.id,
                "seat_ids": [s.id for s in floor.seats],
                "day": day.isoformat(),
                "slot_start": start.isoformat(),
                "slot_end": end.isoformat(),
                "tokens": [create_access_token(uid, "student") for uid in user_ids],
            }
        )
    )
    print(f"floor_id={floor.id} seats={seats} users={len(user_ids)} slot={start.isoformat()} -> {out}")
    await close_redis()
    await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--users", type=int, default=2500)
    parser.add_argument("--seats", type=int, default=50)
    parser.add_argument("--out", type=Path, default=Path("loadtests/data/run.json"))
    args = parser.parse_args()
    asyncio.run(main(args.users, args.seats, args.out))
