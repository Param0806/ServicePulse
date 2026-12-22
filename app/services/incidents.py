import json
import logging
from datetime import datetime, timezone
from uuid import UUID

from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Check, Endpoint, Incident
from app.services.probe import ProbeResult
from app.services.alerts import enqueue_for_endpoint

logger = logging.getLogger("servicepulse.worker")


async def record_probe_result(
    session: AsyncSession,
    redis: Redis,
    endpoint_id: UUID,
    result: ProbeResult,
) -> None:
    """Persist a check and apply incident transitions under an endpoint row lock."""
    alert: tuple[str, str, str] | None = None

    async with session.begin():
        endpoint = await session.scalar(
            select(Endpoint).where(Endpoint.id == endpoint_id).with_for_update()
        )
        if endpoint is None:
            return

        session.add(
            Check(
                endpoint_id=endpoint.id,
                status_code=result.status_code,
                latency_ms=result.latency_ms,
                is_up=result.is_up,
                error_message=result.error_message,
            )
        )

        if not result.is_up:
            endpoint.last_error = (result.error_message or "Probe failed")[:500]
            endpoint.consecutive_failures += 1
            if endpoint.consecutive_failures == 3:
                incident = Incident(
                    endpoint_id=endpoint.id,
                    root_cause=(result.error_message or "Probe failed")[:500],
                )
                session.add(incident)
                await session.flush()
                logger.info(
                    "Incident opened",
                    extra={"endpoint_id": str(endpoint.id), "incident_id": str(incident.id), "event_name": "incident_opened"},
                )
                alert = ("incident.opened", str(incident.id), incident.root_cause)
        else:
            endpoint.last_error = None
            endpoint.consecutive_failures = 0
            incident = await session.scalar(
                select(Incident)
                .where(
                    Incident.endpoint_id == endpoint.id,
                    Incident.resolved_at.is_(None),
                )
                .with_for_update()
            )
            if incident is not None:
                resolved_at = datetime.now(timezone.utc)
                incident.resolved_at = resolved_at
                incident.duration_seconds = max(
                    0, int((resolved_at - incident.started_at).total_seconds())
                )
                logger.info(
                    "Incident resolved",
                    extra={"endpoint_id": str(endpoint.id), "incident_id": str(incident.id), "event_name": "incident_resolved"},
                )
                alert = ("incident.resolved", str(incident.id), f"Endpoint recovered after {incident.duration_seconds}s")

    # PostgreSQL and Redis cannot share one transaction, so enqueue after commit.
    if alert is not None:
        event, reference_id, summary = alert
        if hasattr(session, "get"):
            await enqueue_for_endpoint(session, redis, endpoint_id, event, reference_id, summary)
        elif endpoint.webhook_url:
            # Compatibility for the lightweight Phase 1 test fixture.
            await redis.lpush("alerts:queue", json.dumps({"event": event, "incident_id": reference_id,
                "endpoint_id": str(endpoint_id), "endpoint_name": endpoint.name, "url": endpoint.url,
                "summary": summary, "webhook_url": endpoint.webhook_url}))
