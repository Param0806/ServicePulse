import asyncio
import ipaddress
import socket
import ssl
from datetime import datetime, timezone
from urllib.parse import urlsplit


async def check_certificate(url: str, timeout: float = 5.0) -> tuple[datetime | None, str | None]:
    try:
        parsed = urlsplit(url)
        if parsed.scheme.lower() != "https" or not parsed.hostname:
            raise ValueError("URL must use https and include a hostname")
        hostname, port = parsed.hostname, parsed.port or 443
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        records = await asyncio.wait_for(loop.getaddrinfo(hostname, port, type=socket.SOCK_STREAM), timeout)
        addresses = {record[4][0] for record in records}
        if not addresses or any(not ipaddress.ip_address(address).is_global for address in addresses):
            raise ValueError("Hostname must resolve only to public IP addresses")
        context = ssl.create_default_context()
        last_exc = None
        for address in addresses:
            try:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    raise TimeoutError("TLS certificate check timed out")
                _reader, writer = await asyncio.wait_for(asyncio.open_connection(address, port, ssl=context, server_hostname=hostname), remaining)
                cert = writer.get_extra_info("ssl_object").getpeercert()
                writer.close()
                await asyncio.wait_for(writer.wait_closed(), max(0.01, deadline - loop.time()))
                expiry = datetime.strptime(cert["notAfter"], "%b %d %H:%M:%S %Y %Z").replace(tzinfo=timezone.utc)
                return expiry, None
            except Exception as exc:
                last_exc = exc
        raise last_exc or OSError("TLS connection failed")
    except Exception as exc:
        return None, str(exc)[:500]
