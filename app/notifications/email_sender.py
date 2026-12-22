from email.message import EmailMessage

from app.config import settings
from app.notifications.base import Alert


class EmailSender:
    async def send(self, target: str, alert: Alert, *, secret: str | None = None) -> None:
        import aiosmtplib
        message = EmailMessage()
        message["From"] = settings.smtp_from
        message["To"] = target
        message["Subject"] = f"[ServicePulse] {alert.endpoint_name}: {alert.summary}"
        message.set_content(
            f"Endpoint: {alert.endpoint_name}\nURL: {alert.endpoint_url}\n"
            f"Event: {alert.event}\nTime: {alert.occurred_at.isoformat()}\n"
            f"Next step: Check the endpoint and its recent health history.\n"
        )
        await aiosmtplib.send(
            message, hostname=settings.smtp_host, port=settings.smtp_port,
            username=settings.smtp_user or None, password=settings.smtp_password or None,
            start_tls=settings.smtp_starttls,
        )
