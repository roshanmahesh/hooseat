from app.core.db import get_session
from app.core.redis import get_redis
from app.main import app


class FailingRedis:
    async def ping(self):
        raise ConnectionError("redis is down")


class FailingSession:
    async def execute(self, *args, **kwargs):
        raise ConnectionError("database is down")


async def test_health_ok(client):
    response = await client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok", "redis": "ok"}


async def test_health_reports_redis_down(client):
    app.dependency_overrides[get_redis] = lambda: FailingRedis()

    response = await client.get("/health")

    assert response.status_code == 503
    assert response.json() == {"status": "error", "database": "ok", "redis": "error"}


async def test_health_reports_database_down(client):
    async def failing_session():
        yield FailingSession()

    app.dependency_overrides[get_session] = failing_session

    response = await client.get("/health")

    assert response.status_code == 503
    assert response.json() == {"status": "error", "database": "error", "redis": "ok"}


async def test_liveness_ignores_dependencies(client):
    app.dependency_overrides[get_redis] = lambda: FailingRedis()

    response = await client.get("/health/live")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
