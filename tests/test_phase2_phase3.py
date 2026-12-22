import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from app.models import Endpoint
from app.notifications.base import Alert
from app.notifications.webhook_sender import WebhookSender
from app.services import ssl_alerts
from app.services.ssl_check import check_certificate


def make_endpoint():
    return Endpoint(id=uuid4(), user_id=uuid4(), name="test", url="https://example.test", interval_seconds=60,
                    ssl_alert_level=0, ssl_error_hash=None)


@pytest.mark.asyncio
async def test_ssl_levels_cross_thresholds_once_and_silently_renew(monkeypatch):
    events = []

    async def enqueue(_session, _redis, _endpoint_id, event, reference, summary):
        events.append((event, reference, summary))

    monkeypatch.setattr(ssl_alerts, "enqueue_for_endpoint", enqueue)
    endpoint = make_endpoint()
    now = datetime.now(timezone.utc)
    for days, expected in ((30, 1), (14, 2), (7, 3), (7, 3)):
        await ssl_alerts.apply_ssl_result(None, None, endpoint, now + timedelta(days=days), None)
        assert endpoint.ssl_alert_level == expected
    assert [event for event, *_ in events] == ["ssl.expiring"] * 3
    await ssl_alerts.apply_ssl_result(None, None, endpoint, now + timedelta(days=90), None)
    assert endpoint.ssl_alert_level == 0
    assert len(events) == 3


@pytest.mark.asyncio
async def test_unchanged_ssl_error_is_deduplicated(monkeypatch):
    events = []
    async def enqueue(_session, _redis, _endpoint_id, event, reference, summary):
        events.append((event, reference))
    monkeypatch.setattr(ssl_alerts, "enqueue_for_endpoint", enqueue)
    endpoint = make_endpoint()
    await ssl_alerts.apply_ssl_result(None, None, endpoint, None, "self-signed certificate")
    await ssl_alerts.apply_ssl_result(None, None, endpoint, None, "self-signed certificate")
    assert events == [("ssl.invalid", hashlib.sha256(b"self-signed certificate").hexdigest())]
    assert endpoint.ssl_alert_level == 0


@pytest.mark.asyncio
async def test_private_certificate_target_is_rejected_before_connecting():
    expiry, error = await check_certificate("https://127.0.0.1/")
    assert expiry is None
    assert "public IP" in error


@pytest.mark.asyncio
async def test_webhook_signature_covers_exact_json_body(monkeypatch):
    calls = []
    class Response:
        def raise_for_status(self): pass
    class Client:
        def __init__(self, **kwargs): assert kwargs == {"timeout": 5, "follow_redirects": False}
        async def __aenter__(self): return self
        async def __aexit__(self, *_args): pass
        async def post(self, target, **kwargs): calls.append((target, kwargs)); return Response()
    async def safe(_target): return _target
    monkeypatch.setattr("app.notifications.webhook_sender.httpx.AsyncClient", Client)
    monkeypatch.setattr("app.notifications.webhook_sender.validate_public_http_url", safe)
    alert = Alert("incident.opened", "ref", "API", "https://api.test", "down", datetime(2026, 1, 1, tzinfo=timezone.utc))
    await WebhookSender().send("https://hooks.test/", alert, secret="secret")
    target, kwargs = calls[0]
    body = kwargs["content"]
    expected = "sha256=" + hmac.new(b"secret", body, hashlib.sha256).hexdigest()
    assert kwargs["headers"]["X-ServicePulse-Signature"] == expected
    assert json.loads(body)["event"] == "incident.opened"
