from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from app.models import Endpoint, Incident
from app.services.incidents import record_probe_result
from app.services.probe import ProbeResult


class Transaction:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False


class FakeSession:
    def __init__(self, endpoint, incident=None):
        self.endpoint = endpoint
        self.incident = incident
        self.added = []
        self.scalar_calls = 0

    def begin(self):
        return Transaction()

    async def scalar(self, _statement):
        self.scalar_calls += 1
        return self.endpoint if self.scalar_calls == 1 else self.incident

    def add(self, item):
        self.added.append(item)

    async def flush(self):
        for item in self.added:
            if isinstance(item, Incident) and item.id is None:
                item.id = uuid4()


class FakeRedis:
    def __init__(self):
        self.items = []

    async def lpush(self, _key, value):
        self.items.append(value)


def endpoint(failures=0, webhook_url="https://hooks.example.test/notify"):
    return Endpoint(
        id=uuid4(), user_id=uuid4(), name="Test API", url="https://api.example.test/health",
        interval_seconds=60, webhook_url=webhook_url, consecutive_failures=failures,
    )


@pytest.mark.asyncio
async def test_third_consecutive_failure_opens_one_incident_and_alert():
    monitored = endpoint(failures=2)
    session = FakeSession(monitored)
    redis = FakeRedis()

    await record_probe_result(session, redis, monitored.id, ProbeResult(503, 20, False, "HTTP 503"))

    assert monitored.consecutive_failures == 3
    assert sum(isinstance(item, Incident) for item in session.added) == 1
    assert len(redis.items) == 1
    assert '"event": "incident.opened"' in redis.items[0]


@pytest.mark.asyncio
async def test_first_and_second_failures_do_not_open_an_incident():
    monitored = endpoint(failures=0, webhook_url=None)
    session = FakeSession(monitored)

    await record_probe_result(session, FakeRedis(), monitored.id, ProbeResult(503, 20, False, "HTTP 503"))

    assert monitored.consecutive_failures == 1
    assert not any(isinstance(item, Incident) for item in session.added)


@pytest.mark.asyncio
async def test_later_failures_do_not_create_another_incident():
    monitored = endpoint(failures=3, webhook_url=None)
    session = FakeSession(monitored)

    await record_probe_result(session, FakeRedis(), monitored.id, ProbeResult(503, 20, False, "HTTP 503"))

    assert monitored.consecutive_failures == 4
    assert not any(isinstance(item, Incident) for item in session.added)


@pytest.mark.asyncio
async def test_recovery_resolves_open_incident_and_queues_alert():
    monitored = endpoint(failures=4)
    incident = Incident(
        endpoint_id=monitored.id,
        root_cause="HTTP 503",
        started_at=datetime.now(timezone.utc) - timedelta(seconds=12),
    )
    session = FakeSession(monitored, incident)
    redis = FakeRedis()

    await record_probe_result(session, redis, monitored.id, ProbeResult(200, 11, True, None))

    assert monitored.consecutive_failures == 0
    assert incident.resolved_at is not None
    assert incident.duration_seconds is not None
    assert '"event": "incident.resolved"' in redis.items[0]
