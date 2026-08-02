from typing import Any
from app.auth.base_oauth import BaseOAuthHandler


class YouTubeOAuthHandler(BaseOAuthHandler):
    def __init__(self) -> None:
        super().__init__(
            platform_name="YouTube",
            auth_url="https://accounts.google.com/o/oauth2/v2/auth",
            token_url="https://oauth2.googleapis.com/token",
            scopes="https://www.googleapis.com/auth/youtube.force-ssl",
        )

    def _customize_auth_params(self, params: dict[str, Any]) -> None:
        params["access_type"] = "offline"
        params["prompt"] = "consent"


_handler = YouTubeOAuthHandler()

async def authenticate(client_id: str, client_secret: str) -> bool:
    return await _handler.authenticate(client_id, client_secret)

async def refresh(client_id: str, client_secret: str, refresh_token: str) -> bool:
    return await _handler.refresh(client_id, client_secret, refresh_token)
