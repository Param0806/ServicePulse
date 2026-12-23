from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import httpx
import jwt
import pytest
from fastapi.responses import RedirectResponse

from app.auth import create_access_token
from app.config import settings
from app.models import OAuthAccount, User
from app.oauth import github
from app.routes import oauth


def test_authorization_url_has_state_and_minimal_scope(monkeypatch):
    monkeypatch.setattr(settings, "github_client_id", "test-client")
    monkeypatch.setattr(settings, "github_redirect_uri", "http://localhost/callback")

    query = parse_qs(urlparse(github.authorization_url("one-time-state")).query)

    assert query["state"] == ["one-time-state"]
    assert query["client_id"] == ["test-client"]
    assert query["scope"] == ["read:user user:email"]


@pytest.mark.asyncio
async def test_github_identity_uses_only_verified_primary_email(monkeypatch):
    original_client = httpx.AsyncClient

    def handler(request):
        if request.url.path == "/login/oauth/access_token":
            return httpx.Response(200, json={"access_token": "test-access-token"}, request=request)
        if request.url.path == "/user":
            return httpx.Response(200, json={"id": 42}, request=request)
        return httpx.Response(200, json=[
            {"email": "unverified@example.test", "primary": True, "verified": False},
            {"email": "secondary@example.test", "primary": False, "verified": True},
            {"email": "Owner@Example.test", "primary": True, "verified": True},
        ], request=request)

    monkeypatch.setattr(
        github.httpx,
        "AsyncClient",
        lambda *args, **kwargs: original_client(*args, transport=httpx.MockTransport(handler), **kwargs),
    )

    user_id, email = await github.fetch_github_identity("test-code")

    assert user_id == "42"
    assert email == "owner@example.test"


@pytest.mark.asyncio
async def test_github_login_stores_short_lived_csrf_state(monkeypatch):
    monkeypatch.setattr(settings, "github_client_id", "test-client")
    monkeypatch.setattr(settings, "github_client_secret", "test-secret")

    class FakeRedis:
        saved = None

        async def set(self, key, value, ex):
            self.saved = (key, value, ex)

    class FakeApp:
        state = type("State", (), {"redis": FakeRedis()})()

    request = type("Request", (), {"app": FakeApp()})()
    response = await oauth.github_login(request)

    assert isinstance(response, RedirectResponse)
    assert request.app.state.redis.saved[0].startswith("oauth:state:")
    assert request.app.state.redis.saved[2] == 300
    assert "github.com/login/oauth/authorize" in response.headers["location"]


@pytest.mark.asyncio
@pytest.mark.parametrize("state", [None, "already-consumed"])
async def test_missing_or_reused_state_is_rejected(state):
    class FakeRedis:
        async def getdel(self, _key):
            return None

    request = type("Request", (), {"app": type("App", (), {"state": type("State", (), {"redis": FakeRedis()})()})()})()

    response = await oauth.github_callback(request, code="code", state=state)

    assert isinstance(response, RedirectResponse)
    assert "error=invalid_or_expired_state" in response.headers["location"]


class SessionContext:
    def __init__(self, session):
        self.session = session

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, *_args):
        return False


class OAuthSession:
    def __init__(self, scalar_values):
        self.scalar_values = iter(scalar_values)
        self.added = []
        self.committed = False

    async def scalar(self, _statement):
        return next(self.scalar_values)

    async def get(self, _model, _user_id):
        return next(self.scalar_values)

    def add(self, item):
        self.added.append(item)

    async def flush(self):
        for item in self.added:
            if isinstance(item, User) and item.id is None:
                item.id = uuid4()

    async def commit(self):
        self.committed = True


class ValidStateRedis:
    async def getdel(self, _key):
        return "1"


@pytest.mark.asyncio
async def test_github_email_does_not_auto_link_existing_password_account(monkeypatch):
    existing = User(id=uuid4(), email="owner@example.com", password_hash="local-password-hash")
    session = OAuthSession([None, existing])
    monkeypatch.setattr(oauth, "SessionFactory", lambda: SessionContext(session))
    async def identity(_code):
        return "gh-42", "owner@example.com"
    monkeypatch.setattr(oauth, "fetch_github_identity", identity)

    request = type("Request", (), {"app": type("App", (), {"state": type("State", (), {"redis": ValidStateRedis()})()})()})()
    response = await oauth.github_callback(request, code="code", state="valid")

    assert "error=account_exists_sign_in_with_password" in response.headers["location"]
    assert not session.committed
    assert session.added == []


@pytest.mark.asyncio
async def test_returning_github_account_gets_a_fragment_token(monkeypatch):
    user = User(id=uuid4(), email="owner@example.com", password_hash=None)
    account = OAuthAccount(
        id=uuid4(), user_id=user.id, provider="github", provider_user_id="gh-42",
        provider_email=user.email,
    )
    session = OAuthSession([account, user])
    monkeypatch.setattr(oauth, "SessionFactory", lambda: SessionContext(session))
    async def identity(_code):
        return "gh-42", user.email
    monkeypatch.setattr(oauth, "fetch_github_identity", identity)

    request = type("Request", (), {"app": type("App", (), {"state": type("State", (), {"redis": ValidStateRedis()})()})()})()
    response = await oauth.github_callback(request, code="code", state="valid")
    fragment = parse_qs(urlparse(response.headers["location"]).fragment)
    token = fragment["token"][0]

    assert jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])["sub"] == str(user.id)


@pytest.mark.asyncio
async def test_new_github_user_and_provider_mapping_are_created(monkeypatch):
    session = OAuthSession([None, None])
    monkeypatch.setattr(oauth, "SessionFactory", lambda: SessionContext(session))
    async def identity(_code):
        return "gh-73", "new-owner@example.com"
    monkeypatch.setattr(oauth, "fetch_github_identity", identity)

    request = type("Request", (), {"app": type("App", (), {"state": type("State", (), {"redis": ValidStateRedis()})()})()})()
    response = await oauth.github_callback(request, code="code", state="valid")
    fragment = parse_qs(urlparse(response.headers["location"]).fragment)
    token = jwt.decode(fragment["token"][0], settings.jwt_secret, algorithms=[settings.jwt_algorithm])

    assert session.committed
    user = next(item for item in session.added if isinstance(item, User))
    account = next(item for item in session.added if isinstance(item, OAuthAccount))
    assert user.password_hash is None
    assert account.provider == "github"
    assert account.provider_user_id == "gh-73"
    assert token["sub"] == str(user.id)
