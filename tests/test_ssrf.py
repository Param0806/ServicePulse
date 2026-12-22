import asyncio

import pytest
from fastapi import HTTPException

from app.security import validate_public_http_url


def _address(ip: str):
    return (2, 1, 6, "", (ip, 443))


@pytest.mark.asyncio
async def test_public_ip_url_is_accepted(monkeypatch):
    loop = asyncio.get_running_loop()

    async def resolve(*_args, **_kwargs):
        return [_address("93.184.216.34")]

    monkeypatch.setattr(loop, "getaddrinfo", resolve)
    url = "https://service.example.test/health"

    assert await validate_public_http_url(url) == url


@pytest.mark.asyncio
@pytest.mark.parametrize("ip", ["127.0.0.1", "10.1.2.3", "169.254.169.254", "::1"])
async def test_non_public_ip_url_is_rejected(monkeypatch, ip):
    loop = asyncio.get_running_loop()

    async def resolve(*_args, **_kwargs):
        return [_address(ip)]

    monkeypatch.setattr(loop, "getaddrinfo", resolve)

    with pytest.raises(HTTPException) as error:
        await validate_public_http_url("https://service.example.test/health")

    assert error.value.status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize("url", ["file:///etc/passwd", "http://user:secret@example.com", "https:///missing-host"])
async def test_invalid_scheme_or_credentials_are_rejected(url):
    with pytest.raises(HTTPException) as error:
        await validate_public_http_url(url)

    assert error.value.status_code == 422
