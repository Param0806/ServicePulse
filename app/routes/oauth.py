import secrets
from urllib.parse import quote

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.auth import create_access_token
from app.config import settings
from app.database import SessionFactory
from app.models import OAuthAccount, User
from app.oauth.github import authorization_url, fetch_github_identity

router = APIRouter(prefix="/api/v1/auth/github", tags=["oauth"])
STATE_TTL_SECONDS = 300


def _frontend_redirect(fragment: str) -> RedirectResponse:
    return RedirectResponse(f"{settings.frontend_url.rstrip('/')}/index.html#{fragment}")


@router.get("/login")
async def github_login(request: Request) -> RedirectResponse:
    if not settings.github_client_id or not settings.github_client_secret:
        raise HTTPException(status_code=503, detail="GitHub sign-in is not configured")
    state = secrets.token_urlsafe(32)
    await request.app.state.redis.set(f"oauth:state:{state}", "1", ex=STATE_TTL_SECONDS)
    return RedirectResponse(authorization_url(state), status_code=302)


@router.get("/callback")
async def github_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
) -> RedirectResponse:
    if not state:
        return _frontend_redirect("error=invalid_or_expired_state")
    stored = await request.app.state.redis.getdel(f"oauth:state:{state}")
    if stored is None:
        return _frontend_redirect("error=invalid_or_expired_state")
    if not code:
        return _frontend_redirect("error=github_authorization_failed")

    try:
        github_id, email = await fetch_github_identity(code)
    except (httpx.HTTPError, ValueError):
        return _frontend_redirect("error=github_identity_unavailable")

    async with SessionFactory() as session:
        account = await session.scalar(
            select(OAuthAccount).where(
                OAuthAccount.provider == "github",
                OAuthAccount.provider_user_id == github_id,
            )
        )
        if account:
            user = await session.get(User, account.user_id)
            if user is None:
                return _frontend_redirect("error=account_unavailable")
        else:
            existing_user = await session.scalar(select(User).where(User.email == email))
            if existing_user:
                return _frontend_redirect("error=account_exists_sign_in_with_password")
            user = User(email=email, password_hash=None)
            session.add(user)
            await session.flush()
            session.add(OAuthAccount(
                user_id=user.id,
                provider="github",
                provider_user_id=github_id,
                provider_email=email,
            ))
            try:
                await session.commit()
            except IntegrityError:
                await session.rollback()
                # A concurrent callback may have created the provider mapping.
                account = await session.scalar(
                    select(OAuthAccount).where(
                        OAuthAccount.provider == "github",
                        OAuthAccount.provider_user_id == github_id,
                    )
                )
                if account is None:
                    return _frontend_redirect("error=account_creation_failed")
                user = await session.get(User, account.user_id)
                if user is None:
                    return _frontend_redirect("error=account_unavailable")

        token = create_access_token(user.id)
    return _frontend_redirect(f"token={quote(token, safe='')}")
