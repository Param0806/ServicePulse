from typing import Literal
from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.auth import get_current_user
from app.database import get_db_session
from app.models import Endpoint, Incident, User

router = APIRouter(prefix="/api/v1/incidents", tags=["incidents"])


@router.get("")
async def list_incidents(limit: int = Query(50, ge=1, le=200), status: Literal["all", "open", "resolved"] = "all",
                         user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)):
    query = select(Incident, Endpoint.name).join(Endpoint).where(Endpoint.user_id == user.id)
    if status == "open": query = query.where(Incident.resolved_at.is_(None))
    if status == "resolved": query = query.where(Incident.resolved_at.is_not(None))
    rows = (await session.execute(query.order_by(Incident.started_at.desc()).limit(limit))).all()
    return [{"id": i.id, "endpoint_id": i.endpoint_id, "endpoint_name": name, "started_at": i.started_at,
             "resolved_at": i.resolved_at, "duration_seconds": i.duration_seconds, "root_cause": i.root_cause} for i, name in rows]
