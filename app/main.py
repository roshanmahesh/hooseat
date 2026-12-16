import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api.admin import router as admin_router
from app.api.auth import router as auth_router
from app.api.bookings import router as bookings_router
from app.api.catalog import router as catalog_router
from app.api.health import router as health_router
from app.api.holds import router as holds_router
from app.api.ws import router as ws_router
from app.core.config import get_settings
from app.core.db import SessionLocal, engine
from app.core.errors import ServiceError
from app.core.frontend import register_frontend
from app.core.redis import close_redis, get_redis
from app.services.holds import sweep_expired_holds
from app.services.ws_hub import hub

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger(__name__)


async def _hold_sweeper() -> None:
    interval = get_settings().hold_sweep_interval_seconds
    while True:
        try:
            await sweep_expired_holds(get_redis(), SessionLocal)
        except Exception:
            # Keep sweeping through transient Redis/Postgres errors.
            logger.exception("hold sweeper iteration failed")
        await asyncio.sleep(interval)


@asynccontextmanager
async def lifespan(app: FastAPI):
    tasks = []
    if get_settings().run_background_tasks:
        tasks.append(asyncio.create_task(_hold_sweeper()))
    yield
    await hub.stop()
    for task in tasks:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    await close_redis()
    await engine.dispose()


app = FastAPI(title="HooSeat", lifespan=lifespan)


@app.exception_handler(ServiceError)
async def service_error_handler(request: Request, exc: ServiceError) -> JSONResponse:
    return JSONResponse(
        {"detail": exc.message, "code": exc.code},
        status_code=exc.status_code,
        headers=exc.headers,
    )


app.include_router(health_router)
app.include_router(auth_router)
app.include_router(catalog_router)
app.include_router(holds_router)
app.include_router(bookings_router)
app.include_router(admin_router)
app.include_router(ws_router)
# Last: the SPA catch-all must come after every API route.
register_frontend(app, get_settings().frontend_dist)
