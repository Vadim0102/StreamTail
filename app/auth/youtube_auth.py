from typing import Any
from app.auth.base_oauth import BaseOAuthHandler
from app.utils.http_client import create_client
from app.utils.logger import logger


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


async def _fetch_broadcast_id(access_token: str) -> str:
    """Автоматически запрашивает ID активной или последней созданной трансляции YouTube."""
    if not access_token:
        return ""
    try:
        async with create_client(timeout=10.0) as client:
            url = "https://youtube.googleapis.com/youtube/v3/liveBroadcasts"
            headers = {"Authorization": f"Bearer {access_token}"}

            # 1. Пробуем найти активную онлайн-трансляцию
            resp = await client.get(
                url,
                params={"part": "id", "broadcastStatus": "active", "maxResults": 1},
                headers=headers
            )
            if resp.status_code == 200:
                items = resp.json().get("items", [])
                if items:
                    return items[0]["id"]

            # 2. Если онлайн нет, запрашиваем последнюю из списка всех
            resp_all = await client.get(
                url,
                params={"part": "id", "broadcastStatus": "all", "maxResults": 1},
                headers=headers
            )
            if resp_all.status_code == 200:
                items_all = resp_all.json().get("items", [])
                if items_all:
                    return items_all[0]["id"]
    except Exception as e:
        logger.debug(f"YouTube Auth: не удалось автоматически получить broadcast_id: {e!r}")
    return ""
