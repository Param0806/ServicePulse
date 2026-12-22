import asyncio
import os
import time
import uuid

import pytest
from redis.asyncio import Redis

from app.services.scheduler import SCHEDULE_KEY, EndpointScheduler

REDIS_URL = os.getenv("TEST_REDIS_URL")
pytestmark = pytest.mark.skipif(not REDIS_URL, reason="Set TEST_REDIS_URL to a dedicated test Redis database")


@pytest.fixture
async def redis_client():
    redis = Redis.from_url(REDIS_URL, decode_responses=True)
    await redis.delete(SCHEDULE_KEY)
    yield redis
    await redis.delete(SCHEDULE_KEY)
    await redis.aclose()


@pytest.mark.asyncio
async def test_concurrent_claims_do_not_return_same_endpoint(redis_client):
    scheduler_a = EndpointScheduler(redis_client)
    scheduler_b = EndpointScheduler(redis_client)
    endpoint_ids = [str(uuid.uuid4()) for _ in range(12)]
    await redis_client.zadd(SCHEDULE_KEY, {endpoint_id: 0 for endpoint_id in endpoint_ids})

    claims_a, claims_b = await asyncio.gather(
        scheduler_a.claim_due(batch_size=12, lease_seconds=60),
        scheduler_b.claim_due(batch_size=12, lease_seconds=60),
    )

    claimed_ids = [claim.endpoint_id for claim in claims_a + claims_b]
    assert len(claimed_ids) == len(set(claimed_ids)) == len(endpoint_ids)


@pytest.mark.asyncio
async def test_expired_lease_can_be_claimed_again(redis_client):
    scheduler = EndpointScheduler(redis_client)
    endpoint_id = str(uuid.uuid4())
    await redis_client.zadd(SCHEDULE_KEY, {endpoint_id: 0})

    first = await scheduler.claim_due(batch_size=1, lease_seconds=1)
    await asyncio.sleep(1.1)
    second = await scheduler.claim_due(batch_size=1, lease_seconds=60)

    assert [claim.endpoint_id for claim in first] == [endpoint_id]
    assert [claim.endpoint_id for claim in second] == [endpoint_id]


@pytest.mark.asyncio
async def test_stale_reschedule_is_rejected(redis_client):
    scheduler = EndpointScheduler(redis_client)
    endpoint_id = str(uuid.uuid4())
    await redis_client.zadd(SCHEDULE_KEY, {endpoint_id: 0})
    claim = (await scheduler.claim_due(batch_size=1, lease_seconds=60))[0]
    await redis_client.zadd(SCHEDULE_KEY, {endpoint_id: claim.lease_score + 1})

    assert not await scheduler.reschedule(endpoint_id, claim.lease_score, int(time.time()) + 30)
