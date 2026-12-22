from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


@dataclass(frozen=True)
class Alert:
    event: str
    reference_id: str
    endpoint_name: str
    endpoint_url: str
    summary: str
    occurred_at: datetime


class Sender(Protocol):
    async def send(self, target: str, alert: Alert, *, secret: str | None = None) -> None: ...
