import asyncio
import json
import logging

import httpx
from fastapi import HTTPException
from redis.asyncio import Redis
from sqlalchemy import select
from urllib.parse import urlsplit

from app.config import settings
from app.security import validate_public_http_url
from app.logging_config import configure_logging
from app.database import SessionFactory
from app.models import Endpoint, NotificationChannel, NotificationLog, User
from app.notifications.base import Alert
from app.notifications.registry import get_sender

configure_logging()
logger = logging.getLogger("servicepulse.alert_worker")
QUEUE_KEY = "alerts:queue"
DEAD_LETTER_KEY = "alerts:dead"
PROCESSING_KEY = "alerts:processing"
RETRY_DELAYS = (1, 2, 4)


async def deliver_alert(client: httpx.AsyncClient, payload: dict) -> bool:
    """Send once, then retry after 1, 2, and 4 seconds before giving up."""
    for attempt in range(len(RETRY_DELAYS) + 1):
        try:
            await validate_public_http_url(payload["webhook_url"])
            response = await client.post(payload["webhook_url"], json=payload)
            if 200 <= response.status_code < 300:
                logger.info(
                    "alert_sent incident_id=%s event=%s",
                    payload.get("incident_id"),
                    payload.get("event"),
                    extra={"incident_id": payload.get("incident_id"), "event_name": "alert_sent"},
                )
                return True
            error = f"Webhook returned HTTP {response.status_code}"
        except (httpx.HTTPError, KeyError, HTTPException, ValueError) as exc:
            error = str(exc)

        if attempt == len(RETRY_DELAYS):
            payload["delivery_error"] = error[:500]
            logger.error(
                "alert_dead_letter incident_id=%s event=%s error=%s",
                payload.get("incident_id"),
                payload.get("event"),
                error,
                extra={"incident_id": payload.get("incident_id"), "event_name": "alert_dead_lettered"},
            )
            return False
        await asyncio.sleep(RETRY_DELAYS[attempt])
    return False


async def run_alert_worker() -> None:
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    try:
        # Requeue work left unacknowledged by a worker that stopped unexpectedly.
        while await redis.rpoplpush(PROCESSING_KEY, QUEUE_KEY):
            pass
        async with httpx.AsyncClient(timeout=5.0, follow_redirects=False) as client:
            while True:
                raw_payload = await redis.brpoplpush(QUEUE_KEY, PROCESSING_KEY, timeout=5)
                if raw_payload is None:
                    continue
                try:
                    payload = json.loads(raw_payload)
                    if payload.get("channel_id"):
                        await deliver_channel(redis, payload)
                    else:
                        delivered = await deliver_alert(client, payload)
                        if not delivered:
                            await redis.lpush(DEAD_LETTER_KEY, json.dumps(payload))
                    await redis.lrem(PROCESSING_KEY, 1, raw_payload)
                except (json.JSONDecodeError, TypeError) as exc:
                    await redis.lpush(DEAD_LETTER_KEY, raw_payload)
                    await redis.lrem(PROCESSING_KEY, 1, raw_payload)
                    logger.exception("invalid_alert_dead_lettered: %s", exc)
    finally:
        await redis.aclose()


async def deliver_channel(redis: Redis, payload: dict) -> None:
    channel_type, snapshot, status_value, attempts, last_error = "unknown", "unavailable", "failed", 0, None
    async with SessionFactory() as session:
        channel = await session.scalar(select(NotificationChannel).where(NotificationChannel.id == payload["channel_id"]))
        endpoint = await session.scalar(select(Endpoint).where(Endpoint.id == payload["endpoint_id"]))
        if channel is None or not channel.is_active or endpoint is None:
            last_error = "channel unavailable"
        else:
            channel_type = channel.type
            owner = await session.get(User, channel.user_id)
            snapshot = channel.target if channel.type == "email" else (urlsplit(channel.target).hostname or "")
            if channel.type == "email" and (owner is None or channel.target.casefold() != owner.email.casefold()):
                status_value, last_error = "dead", "Email channel target must match the account owner email"
            else:
                alert = Alert(payload["event"], payload["reference_id"], endpoint.name, endpoint.url,
                              payload["summary"], __import__("datetime").datetime.fromisoformat(payload["occurred_at"]))
                for attempt, delay in enumerate((0, 1, 2, 4), start=1):
                    if delay:
                        await asyncio.sleep(delay)
                    attempts = attempt
                    try:
                        await get_sender(channel.type).send(channel.target, alert, secret=channel.secret)
                        status_value, last_error = "sent", None
                        break
                    except Exception as exc:
                        last_error = str(exc)[:500]
                if status_value != "sent":
                    status_value = "dead"
                    await redis.lpush(DEAD_LETTER_KEY, json.dumps({**payload, "delivery_error": last_error}))
        if endpoint is not None:
            session.add(NotificationLog(endpoint_id=endpoint.id,
                channel_id=channel.id if channel else None, channel_type=channel_type,
                channel_target_snapshot=snapshot, event=payload["event"],
                reference_id=payload["reference_id"], status=status_value,
                attempts=attempts, last_error=last_error))
            await session.commit()


if __name__ == "__main__":
    asyncio.run(run_alert_worker())
