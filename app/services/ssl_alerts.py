import hashlib
from datetime import datetime, timezone
from uuid import UUID

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Endpoint
from app.services.alerts import enqueue_for_endpoint


async def apply_ssl_result(session: AsyncSession, redis: Redis, endpoint: Endpoint,
                           expires_at: datetime | None, error: str | None) -> None:
    endpoint.ssl_checked_at = datetime.now(timezone.utc)
    if error:
        error = error[:500]
        digest = hashlib.sha256(error.encode()).hexdigest()
        endpoint.ssl_error = error
        if endpoint.ssl_error_hash != digest:
            endpoint.ssl_error_hash = digest
            await enqueue_for_endpoint(session, redis, endpoint.id, "ssl.invalid", digest,
                                       f"SSL certificate check failed: {error}")
        return
    endpoint.ssl_error = None
    endpoint.ssl_error_hash = None
    endpoint.ssl_expires_at = expires_at
    days_left = (expires_at - datetime.now(timezone.utc)).total_seconds() / 86400
    new_level = 4 if days_left <= 0 else 3 if days_left <= 7 else 2 if days_left <= 14 else 1 if days_left <= 30 else 0
    previous = endpoint.ssl_alert_level
    endpoint.ssl_alert_level = new_level
    if new_level > previous:
        event = "ssl.expired" if new_level == 4 else "ssl.expiring"
        await enqueue_for_endpoint(session, redis, endpoint.id, event, expires_at.date().isoformat(),
                                   f"TLS certificate expires in {max(0, int(days_left))} days")
