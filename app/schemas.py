from datetime import datetime
from uuid import UUID

from typing import Literal

from pydantic import BaseModel, EmailStr, Field


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=72)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=72)


class UserResponse(BaseModel):
    id: UUID
    email: str
    created_at: datetime


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


class EndpointCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    url: str = Field(min_length=1, max_length=2048)
    interval_seconds: Literal[60, 300]
    webhook_url: str | None = Field(default=None, max_length=2048, description="Deprecated; use notification channels.")


class ChannelCreate(BaseModel):
    type: Literal["email", "webhook"]
    target: str = Field(min_length=1, max_length=2048)


class ChannelResponse(BaseModel):
    id: UUID
    type: str
    target: str
    is_active: bool
    created_at: datetime
    secret: str | None = None


class EndpointChannelsUpdate(BaseModel):
    channel_ids: list[UUID]


class EndpointUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    interval_seconds: Literal[60, 300] | None = None
    is_active: bool | None = None
    url: str | None = None


class EndpointResponse(BaseModel):
    id: UUID
    name: str
    url: str
    interval_seconds: int
    webhook_url: str | None
    is_active: bool
    consecutive_failures: int
    created_at: datetime
    is_up: bool | None = None
    open_incident: bool = False
    uptime_24h_percent: float | None = None
    average_latency_24h_ms: float | None = None
    status: str = "unknown"
    last_checked_at: datetime | None = None
    last_status_code: int | None = None
    last_error: str | None = None
    uptime_24h: float | None = None
    avg_latency_24h_ms: float | None = None
    ssl_days_left: int | None = None
    channel_count: int = 0
    webhook_secret: str | None = None


class EndpointCreated(EndpointResponse):
    pass


class CheckResponse(BaseModel):
    checked_at: datetime
    status_code: int | None
    latency_ms: int | None
    is_up: bool
    error_message: str | None


class IncidentResponse(BaseModel):
    id: UUID
    started_at: datetime
    resolved_at: datetime | None
    duration_seconds: int | None
    root_cause: str


class EndpointStatsResponse(BaseModel):
    uptime_24h_percent: float | None
    uptime_7d_percent: float | None
    average_latency_24h_ms: float | None
    checks: list[CheckResponse]
    incidents: list[IncidentResponse]
