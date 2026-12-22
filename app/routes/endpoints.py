import logging
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import case, exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.database import get_db_session
from app.models import Check, Endpoint, Incident, User, NotificationChannel, EndpointChannel
from app.schemas import EndpointCreate, EndpointResponse, EndpointStatsResponse, EndpointUpdate
from app.security import validate_public_http_url

router = APIRouter(prefix="/api/v1/endpoints", tags=["endpoints"])
logger = logging.getLogger(__name__)


@router.get("", response_model=list[EndpointResponse])
async def list_endpoints(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[dict]:
    latest_is_up = (
        select(Check.is_up)
        .where(Check.endpoint_id == Endpoint.id)
        .order_by(Check.checked_at.desc())
        .limit(1)
        .scalar_subquery()
    )
    has_open_incident = exists(
        select(Incident.id).where(Incident.endpoint_id == Endpoint.id, Incident.resolved_at.is_(None))
    )
    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
    checks_total = select(func.count(Check.id)).where(
        Check.endpoint_id == Endpoint.id, Check.checked_at >= cutoff
    ).correlate(Endpoint).scalar_subquery()
    checks_up = select(func.sum(case((Check.is_up.is_(True), 1), else_=0))).where(
        Check.endpoint_id == Endpoint.id, Check.checked_at >= cutoff
    ).correlate(Endpoint).scalar_subquery()
    average_latency = select(func.avg(Check.latency_ms)).where(
        Check.endpoint_id == Endpoint.id, Check.checked_at >= cutoff,
        Check.latency_ms.is_not(None),
    ).correlate(Endpoint).scalar_subquery()
    latest_checked = select(Check.checked_at).where(Check.endpoint_id == Endpoint.id).order_by(Check.checked_at.desc()).limit(1).scalar_subquery()
    latest_code = select(Check.status_code).where(Check.endpoint_id == Endpoint.id).order_by(Check.checked_at.desc()).limit(1).scalar_subquery()
    channel_count = select(func.count(EndpointChannel.channel_id)).where(EndpointChannel.endpoint_id == Endpoint.id).correlate(Endpoint).scalar_subquery()
    rows = await session.execute(
        select(Endpoint, latest_is_up.label("is_up"), has_open_incident.label("open_incident"), checks_total, checks_up, average_latency, latest_checked, latest_code, channel_count)
        .where(Endpoint.user_id == user.id)
        .order_by(Endpoint.created_at.desc())
    )
    return [
        {**{key: getattr(endpoint, key) for key in ("id", "name", "url", "interval_seconds", "webhook_url", "is_active", "consecutive_failures", "created_at")}, "is_up": is_up, "status": "paused" if not endpoint.is_active else "unknown" if is_up is None else "up" if is_up else "down", "last_checked_at": checked_at, "last_status_code": status_code, "last_error": endpoint.last_error, "open_incident": bool(open_incident), "uptime_24h_percent": round(up_count * 100.0 / total, 2) if total else None, "average_latency_24h_ms": round(float(avg_latency), 2) if avg_latency is not None else None, "uptime_24h": round(up_count * 100.0 / total, 1) if total else None, "avg_latency_24h_ms": round(float(avg_latency), 2) if avg_latency is not None else None, "ssl_days_left": (endpoint.ssl_expires_at - datetime.now(timezone.utc)).days if endpoint.ssl_expires_at else None, "channel_count": channel_total}
        for endpoint, is_up, open_incident, total, up_count, avg_latency, checked_at, status_code, channel_total in rows.all()
    ]


@router.patch("/{endpoint_id}", response_model=EndpointResponse)
async def update_endpoint(endpoint_id: UUID, payload: EndpointUpdate, request: Request,
                          user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)) -> dict:
    if payload.url is not None:
        raise HTTPException(422, "Delete and recreate the endpoint to change its URL")
    endpoint = await session.scalar(select(Endpoint).where(Endpoint.id == endpoint_id, Endpoint.user_id == user.id))
    if endpoint is None:
        raise HTTPException(404, "Endpoint not found")
    fields = payload.model_fields_set
    if "name" in fields and payload.name is not None:
        endpoint.name = payload.name.strip()
    if "interval_seconds" in fields and payload.interval_seconds is not None:
        endpoint.interval_seconds = payload.interval_seconds
    if "is_active" in fields and payload.is_active is not None:
        endpoint.is_active = payload.is_active
        if payload.is_active:
            await request.app.state.redis.zadd("schedule:endpoints", {str(endpoint.id): 0})
            if endpoint.url.lower().startswith("https://"):
                await request.app.state.redis.zadd("schedule:ssl", {str(endpoint.id): 0})
        else:
            await request.app.state.redis.zrem("schedule:endpoints", str(endpoint.id))
            await request.app.state.redis.zrem("schedule:ssl", str(endpoint.id))
    await session.commit()
    await session.refresh(endpoint)
    return {**{key: getattr(endpoint, key) for key in ("id", "name", "url", "interval_seconds", "webhook_url", "is_active", "consecutive_failures", "created_at")}, "is_up": None, "status": "paused" if not endpoint.is_active else "unknown", "last_checked_at": None, "last_status_code": None, "last_error": endpoint.last_error, "open_incident": False, "uptime_24h_percent": None, "average_latency_24h_ms": None, "uptime_24h": None, "avg_latency_24h_ms": None, "ssl_days_left": None, "channel_count": 0}


@router.post("", response_model=EndpointResponse, status_code=status.HTTP_201_CREATED)
async def create_endpoint(
    payload: EndpointCreate,
    request: Request,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict:
    url = await validate_public_http_url(payload.url)
    webhook_url = await validate_public_http_url(payload.webhook_url) if payload.webhook_url else None
    endpoint = Endpoint(
        user_id=user.id,
        name=payload.name.strip(),
        url=url,
        interval_seconds=payload.interval_seconds,
        webhook_url=webhook_url,
    )
    session.add(endpoint)
    await session.commit()
    await session.refresh(endpoint)
    created_webhook_secret = None
    if payload.webhook_url:
        channel = await session.scalar(select(NotificationChannel).where(
            NotificationChannel.user_id == user.id, NotificationChannel.type == "webhook",
            NotificationChannel.target == webhook_url))
        if channel is None:
            import secrets
            channel = NotificationChannel(user_id=user.id, type="webhook", target=webhook_url, secret=secrets.token_urlsafe(32))
            session.add(channel)
            await session.flush()
        created_webhook_secret = channel.secret
        session.add(EndpointChannel(endpoint_id=endpoint.id, channel_id=channel.id))
        await session.commit()
    try:
        await request.app.state.redis.zadd("schedule:endpoints", {str(endpoint.id): 0})
        if url.lower().startswith("https://"):
            await request.app.state.redis.zadd("schedule:ssl", {str(endpoint.id): 0})
    except Exception:
        # The database is authoritative; log and avoid returning 503 after commit so clients do not retry duplicates.
        logger.exception("Endpoint %s saved but failed to schedule in Redis", endpoint.id)
    return {**{key: getattr(endpoint, key) for key in ("id", "name", "url", "interval_seconds", "webhook_url", "is_active", "consecutive_failures", "created_at")}, "is_up": None, "open_incident": False, "uptime_24h_percent": None, "average_latency_24h_ms": None, "webhook_secret": created_webhook_secret}


@router.delete("/{endpoint_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_endpoint(
    endpoint_id: UUID,
    request: Request,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> Response:
    endpoint = await session.scalar(
        select(Endpoint).where(Endpoint.id == endpoint_id, Endpoint.user_id == user.id)
    )
    if endpoint is None:
        raise HTTPException(status_code=404, detail="Endpoint not found")
    await session.delete(endpoint)
    await session.commit()
    await request.app.state.redis.zrem("schedule:endpoints", str(endpoint_id))
    await request.app.state.redis.zrem("schedule:ssl", str(endpoint_id))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{endpoint_id}/stats", response_model=EndpointStatsResponse)
async def endpoint_stats(
    endpoint_id: UUID,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict:
    endpoint = await session.scalar(
        select(Endpoint).where(Endpoint.id == endpoint_id, Endpoint.user_id == user.id)
    )
    if endpoint is None:
        raise HTTPException(status_code=404, detail="Endpoint not found")

    now = datetime.now(timezone.utc)
    since_24h = now - timedelta(hours=24)
    since_7d = now - timedelta(days=7)

    async def uptime_since(since: datetime) -> float | None:
        counts = await session.execute(
            select(
                func.count(Check.id),
                func.sum(case((Check.is_up.is_(True), 1), else_=0)),
            ).where(Check.endpoint_id == endpoint_id, Check.checked_at >= since)
        )
        total, up = counts.one()
        return round((up or 0) * 100.0 / total, 2) if total else None

    average_latency = await session.scalar(
        select(func.avg(Check.latency_ms)).where(
            Check.endpoint_id == endpoint_id,
            Check.checked_at >= since_24h,
            Check.latency_ms.is_not(None),
        )
    )
    checks = await session.scalars(
        select(Check)
        .where(Check.endpoint_id == endpoint_id)
        .order_by(Check.checked_at.desc())
        .limit(20)
    )
    incidents = await session.scalars(
        select(Incident)
        .where(Incident.endpoint_id == endpoint_id)
        .order_by(Incident.started_at.desc())
        .limit(50)
    )
    return {
        "uptime_24h_percent": await uptime_since(since_24h),
        "uptime_7d_percent": await uptime_since(since_7d),
        "average_latency_24h_ms": round(float(average_latency), 2) if average_latency is not None else None,
        "checks": [
            {"checked_at": check.checked_at, "status_code": check.status_code,
             "latency_ms": check.latency_ms, "is_up": check.is_up,
             "error_message": check.error_message}
            for check in checks.all()
        ],
        "incidents": [
            {"id": incident.id, "started_at": incident.started_at,
             "resolved_at": incident.resolved_at,
             "duration_seconds": incident.duration_seconds,
             "root_cause": incident.root_cause}
            for incident in incidents.all()
        ],
    }
