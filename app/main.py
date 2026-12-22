from contextlib import asynccontextmanager
import logging
import time

from fastapi import Depends, FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from redis.asyncio import Redis

from app.config import settings
from app.database import SessionFactory, get_db_session
from app.models import Endpoint
from app.routes.auth import router as auth_router
from app.routes.endpoints import router as endpoints_router
from app.routes.oauth import router as oauth_router
from app.routes.channels import router as channels_router
from app.routes.dashboard import router as dashboard_router
from app.routes.incidents import router as incidents_router
from app.routes.notifications import router as notifications_router
from app.logging_config import configure_logging

logger = logging.getLogger(__name__)
configure_logging()

@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.redis = Redis.from_url(settings.redis_url, decode_responses=True)
    # PostgreSQL is authoritative: restore active schedules after Redis data loss.
    async with SessionFactory() as session:
        endpoint_ids = await session.scalars(
            select(Endpoint.id).where(Endpoint.is_active.is_(True))
        )
        due_now = {str(endpoint_id): int(time.time()) for endpoint_id in endpoint_ids.all()}
        ssl_ids = await session.scalars(select(Endpoint.id).where(Endpoint.is_active.is_(True), Endpoint.url.like("https://%")))
        ssl_due = {str(endpoint_id): int(time.time()) for endpoint_id in ssl_ids.all()}
    if due_now:
        await app.state.redis.zadd("schedule:endpoints", due_now, nx=True)
    if ssl_due:
        await app.state.redis.zadd("schedule:ssl", ssl_due, nx=True)
    try:
        yield
    finally:
        await app.state.redis.aclose()


app = FastAPI(title=settings.app_name, debug=settings.debug, lifespan=lifespan)
app.include_router(auth_router)
app.include_router(endpoints_router)
app.include_router(oauth_router)
app.include_router(channels_router)
app.include_router(dashboard_router)
app.include_router(incidents_router)
app.include_router(notifications_router)


@app.get("/health")
async def health_check(
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, str]:
    """Check that PostgreSQL and Redis are reachable."""
    try:
        await session.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        logger.exception("Database health check failed")
        raise HTTPException(
            status_code=503,
            detail="Database is unavailable",
        ) from exc

    try:
        await app.state.redis.ping()
    except Exception as exc:
        logger.exception("Redis health check failed")
        raise HTTPException(status_code=503, detail="Redis is unavailable") from exc

    return {"status": "ok", "database": "connected", "redis": "connected"}


@app.get("/metrics")
async def metrics() -> dict[str, int]:
    minute = int(time.time()) // 60
    keys = [f"metrics:checks:{value}" for value in range(minute - 4, minute + 1)]
    values = await app.state.redis.mget(keys)
    checks_last_5_minutes = sum(int(value or 0) for value in values)
    alert_queue_length, dead_letter_length = await app.state.redis.llen("alerts:queue"), await app.state.redis.llen("alerts:dead")
    return {
        "checks_last_5_minutes": checks_last_5_minutes,
        "alert_queue_length": alert_queue_length,
        "dead_letter_length": dead_letter_length,
    }


app.mount("/", StaticFiles(directory="static", html=True), name="static")
