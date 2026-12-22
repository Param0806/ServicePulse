from urllib.parse import urlencode

import httpx

from app.config import settings

GITHUB_API = "https://api.github.com"


def authorization_url(state: str) -> str:
    query = urlencode({
        "client_id": settings.github_client_id,
        "redirect_uri": settings.github_redirect_uri,
        "scope": "read:user user:email",
        "state": state,
    })
    return f"https://github.com/login/oauth/authorize?{query}"


async def fetch_github_identity(code: str) -> tuple[str, str]:
    """Exchange an OAuth code and return GitHub's ID and verified primary email."""
    async with httpx.AsyncClient(timeout=10.0, follow_redirects=False) as client:
        token_response = await client.post(
            "https://github.com/login/oauth/access_token",
            headers={"Accept": "application/json"},
            data={
                "client_id": settings.github_client_id,
                "client_secret": settings.github_client_secret,
                "code": code,
                "redirect_uri": settings.github_redirect_uri,
            },
        )
        token_response.raise_for_status()
        access_token = token_response.json().get("access_token")
        if not access_token:
            raise ValueError("GitHub did not return an access token")
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        user_response = await client.get(f"{GITHUB_API}/user", headers=headers)
        user_response.raise_for_status()
        email_response = await client.get(f"{GITHUB_API}/user/emails", headers=headers)
        email_response.raise_for_status()

    github_id = user_response.json().get("id")
    email = next(
        (item.get("email") for item in email_response.json()
         if item.get("primary") and item.get("verified") and item.get("email")),
        None,
    )
    if github_id is None:
        raise ValueError("GitHub did not return a user ID")
    if email is None:
        raise ValueError("No verified primary email is available on this GitHub account")
    return str(github_id), email.strip().lower()
