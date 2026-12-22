import asyncio

import httpx
import pytest

from app import alert_worker


class FakeResponse:
    def __init__(self, status_code):
        self.status_code = status_code


class FakeClient:
    def __init__(self, statuses):
        self.statuses = iter(statuses)
        self.calls = 0

    async def post(self, *_args, **_kwargs):
        self.calls += 1
        status = next(self.statuses)
        return FakeResponse(status)


@pytest.mark.asyncio
async def test_alert_succeeds_without_retry(monkeypatch):
    async def safe_url(_url):
        return _url

    monkeypatch.setattr(alert_worker, "validate_public_http_url", safe_url)
    client = FakeClient([204])
    payload = {"webhook_url": "https://hooks.example.test/notify", "incident_id": "id-1"}

    assert await alert_worker.deliver_alert(client, payload)
    assert client.calls == 1


@pytest.mark.asyncio
async def test_alert_retries_after_three_failed_attempts_then_dead_letters(monkeypatch):
    delays = []

    async def safe_url(_url):
        return _url

    async def no_wait(seconds):
        delays.append(seconds)

    monkeypatch.setattr(alert_worker, "validate_public_http_url", safe_url)
    monkeypatch.setattr(alert_worker.asyncio, "sleep", no_wait)
    client = FakeClient([500, 500, 500, 500])
    payload = {"webhook_url": "https://hooks.example.test/notify", "incident_id": "id-2"}

    assert not await alert_worker.deliver_alert(client, payload)
    assert client.calls == 4
    assert delays == [1, 2, 4]
    assert "delivery_error" in payload


@pytest.mark.asyncio
async def test_http_error_is_retried(monkeypatch):
    async def safe_url(_url):
        return _url

    async def no_wait(_seconds):
        return None

    class BrokenClient:
        calls = 0

        async def post(self, *_args, **_kwargs):
            self.calls += 1
            if self.calls < 2:
                raise httpx.ConnectError("temporary connection failure")
            return FakeResponse(200)

    monkeypatch.setattr(alert_worker, "validate_public_http_url", safe_url)
    monkeypatch.setattr(asyncio, "sleep", no_wait)
    client = BrokenClient()

    assert await alert_worker.deliver_alert(client, {"webhook_url": "https://hooks.example.test/notify"})
    assert client.calls == 2
