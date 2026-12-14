import asyncio
import logging

from fastapi import APIRouter, Depends, Response, status
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.redis import get_redis
from app.schemas.health import ComponentStatus, HealthResponse

logger = logging.getLogger(__name__)
router = APIRouter(tags=["health"])

CHECK_TIMEOUT_SECONDS = 2.0


async def _check(name: str, coro) -> ComponentStatus:
    # A hung dependency must not hang the health check: the load balancer
    # needs a fast answer, so each probe gets a hard timeout.
    try:
        await asyncio.wait_for(coro, timeout=CHECK_TIMEOUT_SECONDS)
        return "ok"
    except Exception:
        logger.exception("health check failed: %s", name)
        return "error"


@router.get(
    "/health",
    response_model=HealthResponse,
    responses={503: {"model": HealthResponse}},
)
async def health(
    response: Response,
    session: AsyncSession = Depends(get_session),
    redis: Redis = Depends(get_redis),
) -> HealthResponse:
    db_status, redis_status = await asyncio.gather(
        _check("database", session.execute(text("SELECT 1"))),
        _check("redis", redis.ping()),
    )
    healthy = db_status == "ok" and redis_status == "ok"
    if not healthy:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return HealthResponse(
        status="ok" if healthy else "error",
        database=db_status,
        redis=redis_status,
    )


@router.get("/health/live")
async def live() -> dict[str, str]:
    """Liveness: the process is up and serving. No dependency checks.

    This is what the load balancer and ECS probe. If it checked Postgres and
    Redis, a Redis outage would mark every task unhealthy and ECS would keep
    killing and replacing them, turning a degraded-but-working API (confirm
    falls back to Postgres, seat maps skip the cache) into a full outage.
    /health above is the deep check, for dashboards and alarms.
    """
    return {"status": "ok"}
