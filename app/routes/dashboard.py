from datetime import datetime, timedelta, timezone
from fastapi import APIRouter, Depends, Query
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.database import get_db_session
from app.models import Check, Endpoint, Incident, User
from app.services.dashboard_queries import latency_rows

router = APIRouter(prefix="/api/v1/dashboard", tags=["dashboard"])


@router.get("/summary")
async def summary(user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)):
    endpoints = (await session.scalars(select(Endpoint).where(Endpoint.user_id == user.id))).all()
    active = [e for e in endpoints if e.is_active]
    up = down = 0
    uptimes = []
    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
    for endpoint in active:
        latest = await session.scalar(select(Check.is_up).where(Check.endpoint_id == endpoint.id).order_by(Check.checked_at.desc()).limit(1))
        up += int(latest is True); down += int(latest is False)
        total, successes = (await session.execute(select(func.count(Check.id), func.sum(case((Check.is_up, 1), else_=0))).where(Check.endpoint_id == endpoint.id, Check.checked_at >= cutoff))).one()
        if total:
            uptimes.append((successes or 0) * 100 / total)
    open_count = await session.scalar(select(func.count(Incident.id)).join(Endpoint).where(Endpoint.user_id == user.id, Incident.resolved_at.is_(None)))
    ssl_count = sum(1 for e in active if e.ssl_error is None and e.ssl_expires_at and e.ssl_expires_at <= datetime.now(timezone.utc) + timedelta(days=30))
    return {"endpoints_total": len(endpoints), "endpoints_up": up, "endpoints_down": down,
            "open_incidents": open_count or 0, "avg_uptime_24h": round(sum(uptimes) / len(uptimes), 1) if uptimes else None,
            "ssl_expiring_30d": ssl_count}


@router.get("/latency")
async def latency(hours: int = Query(default=24, ge=1, le=168), user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)):
    endpoints = (await session.scalars(select(Endpoint).where(Endpoint.user_id == user.id, Endpoint.is_active.is_(True)).order_by(Endpoint.created_at).limit(10))).all()
    names = {e.id: e.name for e in endpoints}
    rows = await latency_rows(session, user.id, hours)
    series = {str(e.id): {"endpoint_id": str(e.id), "name": e.name, "points": []} for e in endpoints}
    for endpoint_id, bucket, avg_ms, down in rows:
        key = str(endpoint_id)
        if key in series:
            series[key]["points"].append({"bucket": bucket, "avg_ms": round(float(avg_ms), 2) if avg_ms is not None else None, "down": bool(down)})
    return {"series": list(series.values())}
