import asyncio
import logging
import time
from uuid import UUID

from redis.asyncio import Redis
from sqlalchemy import select

from app.config import settings
from app.database import SessionFactory
from app.models import Endpoint
from app.logging_config import configure_logging
from app.services.incidents import record_probe_result
from app.services.probe import probe_endpoint
from app.services.scheduler import EndpointClaim, EndpointScheduler, claim_due, reschedule
from app.services.ssl_check import check_certificate
from app.services.ssl_alerts import apply_ssl_result

configure_logging()
logger = logging.getLogger("servicepulse.worker")
MAX_CONCURRENT_PROBES = 10


async def process_claim(
    claim: EndpointClaim, endpoint: Endpoint, scheduler: EndpointScheduler, redis: Redis
) -> None:
    result = await probe_endpoint(endpoint.url)

    async with SessionFactory() as session:
        await record_probe_result(session, redis, endpoint.id, result)

    minute_key = f"metrics:checks:{int(time.time()) // 60}"
    await redis.incr(minute_key)
    await redis.expire(minute_key, 3600)

    next_run = int(time.time()) + endpoint.interval_seconds
    rescheduled = await scheduler.reschedule(
        claim.endpoint_id, claim.lease_score, next_run
    )
    if not rescheduled:
        logger.warning(
            "Lease lost while rescheduling endpoint",
            extra={"endpoint_id": claim.endpoint_id, "event_name": "lease_lost_on_reschedule"},
        )
    logger.info(
        "probe_complete endpoint_id=%s is_up=%s latency_ms=%s rescheduled=%s",
        claim.endpoint_id,
        result.is_up,
        result.latency_ms,
        rescheduled,
        extra={"endpoint_id": claim.endpoint_id, "event_name": "probe_result"},
    )


async def run_worker() -> None:
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    scheduler = EndpointScheduler(redis)
    semaphore = asyncio.Semaphore(MAX_CONCURRENT_PROBES)

    async def limited_process(claim: EndpointClaim, endpoint: Endpoint) -> None:
        async with semaphore:
            try:
                await process_claim(claim, endpoint, scheduler, redis)
            except Exception:
                logger.exception(
                    "Probe processing failed",
                    extra={"endpoint_id": claim.endpoint_id, "event_name": "probe_failed"},
                )

    try:
        while True:
            claims = await scheduler.claim_due(batch_size=20, lease_seconds=60)
            ssl_now = int(time.time())
            ssl_ids = await claim_due(redis, "schedule:ssl", ssl_now, 5, 60)
            if not claims and not ssl_ids:
                await asyncio.sleep(1)
                continue

            logger.info("leases_claimed count=%s", len(claims))

            endpoint_ids = [UUID(claim.endpoint_id) for claim in claims]
            async with SessionFactory() as session:
                result = await session.scalars(
                    select(Endpoint).where(
                        Endpoint.id.in_(endpoint_ids), Endpoint.is_active.is_(True)
                    )
                )
                endpoints_by_id = {str(endpoint.id): endpoint for endpoint in result.all()}
                ssl_result = await session.scalars(select(Endpoint).where(
                    Endpoint.id.in_([UUID(value) for value in ssl_ids]) if ssl_ids else Endpoint.id.is_(None),
                    Endpoint.is_active.is_(True)))
                ssl_endpoints_by_id = {str(endpoint.id): endpoint for endpoint in ssl_result.all()}

            tasks = [
                limited_process(claim, endpoints_by_id[claim.endpoint_id])
                for claim in claims
                if claim.endpoint_id in endpoints_by_id
            ]
            stale_ids = [
                claim.endpoint_id
                for claim in claims
                if claim.endpoint_id not in endpoints_by_id
            ]
            if stale_ids:
                await redis.zrem("schedule:endpoints", *stale_ids)
                logger.info("stale_schedules_removed count=%s", len(stale_ids))
            async def run_ssl(endpoint_id: str) -> None:
                endpoint = ssl_endpoints_by_id.get(endpoint_id)
                if endpoint is None:
                    await redis.zrem("schedule:ssl", endpoint_id)
                    return
                async with semaphore:
                    expiry, error = await check_certificate(endpoint.url)
                    async with SessionFactory() as session:
                        async with session.begin():
                            current = await session.scalar(select(Endpoint).where(Endpoint.id == endpoint.id).with_for_update())
                            if current is not None and current.is_active:
                                await apply_ssl_result(session, redis, current, expiry, error)
                    await reschedule(redis, "schedule:ssl", endpoint_id, ssl_now + 60,
                                     int(time.time()) + (3600 if error else 86400))
            tasks.extend(asyncio.create_task(run_ssl(value)) for value in ssl_ids)
            await asyncio.gather(*tasks)
    finally:
        await redis.aclose()


if __name__ == "__main__":
    asyncio.run(run_worker())
