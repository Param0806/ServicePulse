import asyncio
import ipaddress
import socket
from urllib.parse import urlsplit

from fastapi import HTTPException


async def validate_public_http_url(value: str) -> str:
    """Require an HTTP(S) URL whose resolved addresses are all globally routable."""
    try:
        parsed = urlsplit(value)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            raise ValueError("URL must use http or https and include a hostname")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("URL must not contain embedded credentials")
        port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
        records = await asyncio.get_running_loop().getaddrinfo(
            parsed.hostname, port, type=socket.SOCK_STREAM
        )
        addresses = {record[4][0] for record in records}
        if not addresses or any(not ipaddress.ip_address(address).is_global for address in addresses):
            raise ValueError("URL hostname must resolve only to public IP addresses")
    except (ValueError, OSError, UnicodeError) as exc:
        raise HTTPException(status_code=422, detail=f"Unsafe or invalid URL: {exc}") from exc
    return value
