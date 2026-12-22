import hashlib
import hmac

import httpx

from app.notifications.base import Alert
from app.security import validate_public_http_url


class WebhookSender:
    async def send(self, target: str, alert: Alert, *, secret: str | None = None) -> None:
        await validate_public_http_url(target)
        payload = {
            "event": alert.event, "reference_id": alert.reference_id,
            "endpoint": alert.endpoint_name, "url": alert.endpoint_url,
            "summary": alert.summary, "occurred_at": alert.occurred_at.isoformat(),
        }
        import json
        body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()
        signature = hmac.new((secret or "").encode(), body, hashlib.sha256).hexdigest()
        async with httpx.AsyncClient(timeout=5, follow_redirects=False) as client:
            response = await client.post(target, content=body, headers={
                "Content-Type": "application/json", "X-ServicePulse-Signature": f"sha256={signature}"
            })
            response.raise_for_status()
