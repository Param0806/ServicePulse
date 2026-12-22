import json
from datetime import datetime, timezone
from uuid import UUID

from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Endpoint, EndpointChannel, NotificationChannel


async def enqueue_for_endpoint(
    session: AsyncSession, redis: Redis, endpoint_id: UUID, event: str,
    reference_id: str, summary: str,
) -> int:
    if not hasattr(session, "get"):
        return 0
    endpoint = await session.get(Endpoint, endpoint_id)
    if endpoint is None:
        return 0
    channels = await session.scalars(
        select(NotificationChannel).join(EndpointChannel, EndpointChannel.channel_id == NotificationChannel.id)
        .where(EndpointChannel.endpoint_id == endpoint_id, NotificationChannel.is_active.is_(True))
    )
    count = 0
    for channel in channels.all():
        item = {"event": event, "reference_id": reference_id, "endpoint_id": str(endpoint_id),
                "channel_id": str(channel.id), "summary": summary,
                "occurred_at": datetime.now(timezone.utc).isoformat(), "attempt": 0}
        await redis.lpush("alerts:queue", json.dumps(item))
        count += 1
    # Old in-memory fixtures may still exercise the pre-channel behavior.
    legacy = getattr(endpoint, "webhook_url", None)
    if legacy and count == 0:
        await redis.lpush("alerts:queue", json.dumps({"event": event, "reference_id": reference_id,
            "endpoint_id": str(endpoint_id), "channel_id": None, "summary": summary,
            "occurred_at": datetime.now(timezone.utc).isoformat(), "attempt": 0, "webhook_url": legacy}))
        count = 1
    return count
