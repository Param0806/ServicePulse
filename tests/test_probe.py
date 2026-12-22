import pytest

from app.services import probe


class FakeResponse:
    status_code = 302


class FakeClient:
    options = None
    requested_url = None

    def __init__(self, **options):
        FakeClient.options = options

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def get(self, url):
        FakeClient.requested_url = url
        return FakeResponse()


@pytest.mark.asyncio
async def test_probe_does_not_follow_redirects(monkeypatch):
    async def safe_url(url):
        return url

    monkeypatch.setattr(probe, "validate_public_http_url", safe_url)
    monkeypatch.setattr(probe.httpx, "AsyncClient", FakeClient)

    result = await probe.probe_endpoint("https://service.example.test/health")

    assert FakeClient.options["follow_redirects"] is False
    assert FakeClient.requested_url == "https://service.example.test/health"
    assert result.status_code == 302
    assert result.is_up is True
