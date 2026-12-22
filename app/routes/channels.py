import secrets
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.database import get_db_session
from app.models import Endpoint, EndpointChannel, NotificationChannel, User
from app.schemas import ChannelCreate, ChannelResponse, EndpointChannelsUpdate
from app.security import validate_public_http_url

router = APIRouter(prefix="/api/v1", tags=["channels"])


@router.get("/channels", response_model=list[ChannelResponse], response_model_exclude_none=True)
async def list_channels(user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)):
    rows = await session.scalars(select(NotificationChannel).where(NotificationChannel.user_id == user.id).order_by(NotificationChannel.created_at))
    return [{"id": c.id, "type": c.type, "target": c.target, "is_active": c.is_active, "created_at": c.created_at} for c in rows.all()]


@router.post("/channels", response_model=ChannelResponse, status_code=status.HTTP_201_CREATED)
async def create_channel(payload: ChannelCreate, user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)):
    if payload.type == "email":
        if payload.target.casefold() != user.email.casefold():
            raise HTTPException(422, "Email channels can only use your account email")
        target, secret = user.email, None
    else:
        target, secret = await validate_public_http_url(payload.target), secrets.token_urlsafe(32)
    existing = await session.scalar(select(NotificationChannel).where(NotificationChannel.user_id == user.id, NotificationChannel.type == payload.type, NotificationChannel.target == target))
    if existing:
        raise HTTPException(409, "Channel already exists")
    channel = NotificationChannel(user_id=user.id, type=payload.type, target=target, secret=secret)
    session.add(channel)
    await session.commit()
    await session.refresh(channel)
    return {"id": channel.id, "type": channel.type, "target": channel.target, "is_active": channel.is_active, "created_at": channel.created_at, "secret": channel.secret}


@router.delete("/channels/{channel_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_channel(channel_id: UUID, user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)):
    channel = await session.scalar(select(NotificationChannel).where(NotificationChannel.id == channel_id, NotificationChannel.user_id == user.id))
    if channel is None:
        raise HTTPException(404, "Channel not found")
    await session.delete(channel)
    await session.commit()
    return Response(status_code=204)


@router.put("/endpoints/{endpoint_id}/channels", status_code=204)
async def replace_endpoint_channels(endpoint_id: UUID, payload: EndpointChannelsUpdate, request: Request, user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)):
    endpoint = await session.scalar(select(Endpoint).where(Endpoint.id == endpoint_id, Endpoint.user_id == user.id))
    if endpoint is None:
        raise HTTPException(404, "Endpoint not found")
    ids = set(payload.channel_ids)
    channels = (await session.scalars(select(NotificationChannel.id).where(NotificationChannel.id.in_(ids), NotificationChannel.user_id == user.id))).all() if ids else []
    if set(channels) != ids:
        raise HTTPException(404, "Channel not found")
    await session.execute(delete(EndpointChannel).where(EndpointChannel.endpoint_id == endpoint_id))
    session.add_all([EndpointChannel(endpoint_id=endpoint_id, channel_id=channel_id) for channel_id in ids])
    await session.commit()
    return Response(status_code=204)
