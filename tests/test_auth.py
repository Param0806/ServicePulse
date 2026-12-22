from datetime import datetime, timedelta, timezone
from uuid import uuid4

import jwt
import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

from app.auth import create_access_token, get_current_user, hash_password, verify_password
from app.config import settings
from app.models import User
from app.routes.auth import login
from app.schemas import LoginRequest


def test_password_hash_round_trip():
    password = "a-local-test-password-123"
    hashed = hash_password(password)

    assert hashed != password
    assert verify_password(password, hashed)
    assert not verify_password("incorrect-password", hashed)


def test_access_token_contains_user_and_expiry():
    user_id = uuid4()

    payload = jwt.decode(
        create_access_token(user_id),
        settings.jwt_secret,
        algorithms=[settings.jwt_algorithm],
    )

    assert payload["sub"] == str(user_id)
    assert payload["exp"] > datetime.now(timezone.utc).timestamp()


@pytest.mark.asyncio
async def test_expired_token_is_rejected_before_database_lookup():
    token = jwt.encode(
        {"sub": str(uuid4()), "exp": datetime.now(timezone.utc) - timedelta(minutes=1)},
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)

    class NoDatabaseAccess:
        async def get(self, *_args):
            raise AssertionError("Expired token should be rejected before querying the user")

    with pytest.raises(HTTPException) as error:
        await get_current_user(credentials, NoDatabaseAccess())

    assert error.value.status_code == 401


@pytest.mark.asyncio
async def test_login_rejects_an_incorrect_password():
    user = User(id=uuid4(), email="owner@example.com", password_hash=hash_password("correct-password"))

    class UserSession:
        async def scalar(self, _statement):
            return user

    with pytest.raises(HTTPException) as error:
        await login(LoginRequest(email=user.email, password="wrong-password"), UserSession())

    assert error.value.status_code == 401
