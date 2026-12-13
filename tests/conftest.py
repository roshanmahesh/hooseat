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
