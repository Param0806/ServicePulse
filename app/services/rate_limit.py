import hashlib
import logging

from fastapi import Request

from app.config import settings

logger = logging.getLogger(__name__)


def client_ip(request: Request) -> str:
    if settings.trust_proxy_headers:
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded.strip():
            return forwarded.split(",", 1)[0].strip()
    return request.client.host if request.client else "unknown"


def email_key(email: str) -> str:
    digest = hashlib.sha256(email.strip().lower().encode()).hexdigest()
    return f"ratelimit:login:email:{digest}"


def ip_key(ip: str) -> str:
    return f"ratelimit:login:ip:{ip}"


async def blocked(redis, email: str, ip: str) -> int | None:
    try:
        retry_values = []
        for key, limit in ((email_key(email), settings.login_rate_limit_per_email),
                           (ip_key(ip), settings.login_rate_limit_per_ip)):
            value = await redis.get(key)
            if value is not None and int(value) >= limit:
                ttl = await redis.ttl(key)
                retry_values.append(max(1, ttl))
        return min(retry_values) if retry_values else None
    except Exception:
        logger.warning("login rate limit unavailable", extra={"event": "rate_limit_unavailable"}, exc_info=True)
    return None


async def record_failure(redis, email: str, ip: str) -> None:
    try:
        async with redis.pipeline(transaction=True) as pipeline:
            pipeline.incr(email_key(email)); pipeline.expire(email_key(email), settings.login_rate_limit_window_seconds, nx=True)
            pipeline.incr(ip_key(ip)); pipeline.expire(ip_key(ip), settings.login_rate_limit_window_seconds, nx=True)
            await pipeline.execute()
    except Exception:
        logger.warning("login rate limit unavailable", extra={"event": "rate_limit_unavailable"}, exc_info=True)
