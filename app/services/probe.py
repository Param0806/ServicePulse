import time
from dataclasses import dataclass

import httpx
from fastapi import HTTPException

from app.security import validate_public_http_url


@dataclass(frozen=True)
class ProbeResult:
    status_code: int | None
    latency_ms: int | None
    is_up: bool
    error_message: str | None


async def probe_endpoint(url: str) -> ProbeResult:
    # Re-resolve and validate on every run to reduce DNS-rebinding risk.
    try:
        await validate_public_http_url(url) #DNS rebinding mitigation: it means the domain name will be initially pointing to the public ip but after a small time it will point to the risly ip address. So we need to validate the url every time we probe it.
    except HTTPException as exc:
        return ProbeResult(None, None, False, str(exc.detail)[:500])

    started_at = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=5.0, follow_redirects=False) as client:
            response = await client.get(url)
        latency_ms = int((time.perf_counter() - started_at) * 1000)
        is_up = 200 <= response.status_code < 400
        error_message = None if is_up else f"HTTP {response.status_code}"
        return ProbeResult(response.status_code, latency_ms, is_up, error_message)
    except httpx.TimeoutException:
        error = "Request timed out"
    except httpx.RequestError as exc:
        error = f"Connection error: {exc}"

    latency_ms = int((time.perf_counter() - started_at) * 1000)
    return ProbeResult(None, latency_ms, False, error[:500])
