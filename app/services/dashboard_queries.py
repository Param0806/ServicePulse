from datetime import datetime, timedelta, timezone
from sqlalchemy import func, select, text

from app.models import Check, Endpoint


async def latency_rows(session, user_id, hours: int):
    bucket = func.date_bin(text("'5 minutes'::interval"), Check.checked_at, text("TIMESTAMPTZ '2000-01-01'"))
    statement = (select(Check.endpoint_id, bucket.label("bucket"),
        func.avg(Check.latency_ms).filter(Check.is_up.is_(True)).label("avg_ms"),
        func.bool_and(~Check.is_up).label("down"))
        .join(Endpoint, Endpoint.id == Check.endpoint_id)
        .where(Endpoint.user_id == user_id, Endpoint.is_active.is_(True),
               Check.checked_at >= datetime.now(timezone.utc) - timedelta(hours=hours))
        .group_by(Check.endpoint_id, bucket).order_by(bucket))
    return (await session.execute(statement)).all()
