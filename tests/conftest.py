"""Test setup: every test runs against a dedicated test database and Redis DB.

The app reads DATABASE_URL / REDIS_URL at import time, so they are redirected
to the test targets here, before anything from `app` is imported.
"""

import os
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from urllib.parse import urlparse

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+asyncpg://hooseat:hooseat@localhost:5433/hooseat_test",
)
TEST_REDIS_URL = os.environ.get("TEST_REDIS_URL", "redis://localhost:6379/15")

# Tests drop the whole schema and flush Redis: refuse to point at anything
# that is not unmistakably a test target.
if not urlparse(TEST_DATABASE_URL).path.lstrip("/").endswith("_test"):
    raise RuntimeError(f"TEST_DATABASE_URL must name a *_test database: {TEST_DATABASE_URL}")
if urlparse(TEST_REDIS_URL).path.lstrip("/") != "15":
    raise RuntimeError(f"TEST_REDIS_URL must use Redis DB 15: {TEST_REDIS_URL}")

os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ["REDIS_URL"] = TEST_REDIS_URL
# Minimum bcrypt cost: password hashing correctness doesn't depend on it, and
# the default (12) would make auth tests take seconds each.
os.environ["BCRYPT_ROUNDS"] = "4"
os.environ["RUN_BACKGROUND_TASKS"] = "false"

import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402

from app.core.db import SessionLocal, engine  # noqa: E402
from app.core.redis import get_redis  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Base  # noqa: E402

ALEMBIC_INI = Path(__file__).resolve().parent.parent / "alembic.ini"


async def run_alembic(fn: Callable, *args) -> None:
    """Run an Alembic command on a connection from the test engine.

    alembic/env.py picks the connection up from config.attributes, so
    migrations run inside the test event loop instead of asyncio.run().
    """
    cfg = Config(str(ALEMBIC_INI))
    cfg.attributes["configure_logger"] = False

    def _run(sync_connection) -> None:
        cfg.attributes["connection"] = sync_connection
        fn(cfg, *args)

    async with engine.begin() as connection:
        await connection.run_sync(_run)


@pytest.fixture(scope="session", autouse=True)
async def migrated_database() -> AsyncIterator[None]:
    async with engine.begin() as connection:
        await connection.execute(text("DROP SCHEMA public CASCADE"))
        await connection.execute(text("CREATE SCHEMA public"))
    await run_alembic(command.upgrade, "head")
    yield
    from app.services.ws_hub import hub

    await hub.stop()
    await engine.dispose()


@pytest.fixture(autouse=True)
async def clean_state() -> AsyncIterator[None]:
    yield
    tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
    async with engine.begin() as connection:
        await connection.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    await get_redis().flushdb()
    app.dependency_overrides.clear()


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as s:
        yield s


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


# ---------------------------------------------------------------------------
# Domain helpers shared by booking/hold tests
# ---------------------------------------------------------------------------

from datetime import datetime, timedelta  # noqa: E402

from redis.asyncio import Redis  # noqa: E402

from app.core import clock  # noqa: E402
from app.core.security import create_access_token  # noqa: E402
from app.models import Floor, Library, Seat, User, UserRole  # noqa: E402
from app.services.slots import SLOT, floor_to_slot  # noqa: E402


def slot_at(hours_ahead: float = 24, plus_slots: int = 0) -> datetime:
    """A 30-minute-aligned time comfortably in the future."""
    return floor_to_slot(clock.utcnow() + timedelta(hours=hours_ahead)) + plus_slots * SLOT


def hold_body(seat_id: int, start: datetime, slots: int = 1) -> dict:
    return {
        "seat_id": seat_id,
        "slot_start": start.isoformat(),
        "slot_end": (start + slots * SLOT).isoformat(),
    }


def dead_redis() -> Redis:
    """A client pointed at a port nothing listens on: every call fails fast,
    exactly like a Redis outage does for the app."""
    return Redis.from_url(
        "redis://127.0.0.1:1/0", decode_responses=True, socket_connect_timeout=0.2
    )


@pytest.fixture
async def seats(session) -> list[Seat]:
    floor_seats = [Seat(label=f"2A{i}", x=i, y=0) for i in range(1, 4)]
    session.add(Library(name="Test Library", floors=[Floor(name="L2", level=2, seats=floor_seats)]))
    await session.commit()
    return floor_seats


@pytest.fixture
def make_user(session):
    counter = {"n": 0}

    async def _make(email: str | None = None, role: str = "student") -> tuple[User, dict]:
        counter["n"] += 1
        user = User(
            email=email or f"user{counter['n']}@virginia.edu",
            hashed_password="x",
            role=UserRole(role),
        )
        session.add(user)
        await session.commit()
        token = create_access_token(user.id, role)
        return user, {"Authorization": f"Bearer {token}"}

    return _make
