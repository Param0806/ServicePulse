from typing import Annotated
from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from urllib.parse import urlsplit
from app.auth import get_current_user
from app.database import get_db_session
from app.models import Endpoint, NotificationLog, User

router = APIRouter(prefix="/api/v1/notifications", tags=["notifications"])


@router.get("")
async def list_notifications(limit: int = Query(50, ge=1, le=200), user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)):
    rows = (await session.execute(select(NotificationLog, Endpoint.name).join(Endpoint).where(Endpoint.user_id == user.id)
        .order_by(NotificationLog.created_at.desc()).limit(limit))).all()
    result = []
    for n, name in rows:
        target = n.channel_target_snapshot
        if n.channel_type == "webhook":
            target = urlsplit(target if "://" in target else "//" + target).hostname or target
        result.append({"id": n.id, "created_at": n.created_at, "event": n.event, "status": n.status,
                       "attempts": n.attempts, "last_error": n.last_error, "endpoint_name": name,
                       "channel_type": n.channel_type, "channel_target_snapshot": target})
    return result
