from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.models import User
from app.routes.endpoints import delete_endpoint, endpoint_stats


class MissingEndpointSession:
    async def scalar(self, _statement):
        return None


@pytest.mark.asyncio
async def test_delete_of_another_users_or_unknown_endpoint_returns_404():
    user = User(id=uuid4(), email="owner@example.test", password_hash=None)
    request = type("Request", (), {"app": type("App", (), {"state": type("State", (), {"redis": None})()})()})()

    with pytest.raises(HTTPException) as error:
        await delete_endpoint(uuid4(), request, user, MissingEndpointSession())

    assert error.value.status_code == 404


@pytest.mark.asyncio
async def test_stats_of_another_users_or_unknown_endpoint_returns_404():
    user = User(id=uuid4(), email="owner@example.test", password_hash=None)

    with pytest.raises(HTTPException) as error:
        await endpoint_stats(uuid4(), user, MissingEndpointSession())

    assert error.value.status_code == 404
