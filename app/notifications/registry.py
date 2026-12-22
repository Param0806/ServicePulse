from app.notifications.email_sender import EmailSender
from app.notifications.webhook_sender import WebhookSender

SENDERS = {"email": EmailSender(), "webhook": WebhookSender()}


def get_sender(channel_type: str):
    return SENDERS[channel_type]
