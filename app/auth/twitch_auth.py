from typing import Any
from app.auth.base_oauth import BaseOAuthHandler
from app.utils.http_client import create_client
from app.utils.logger import logger


class TwitchOAuthHandler(BaseOAuthHandler):
    def __init__(self) -> None:
        super().__init__(
            platform_name="Twitch",
            auth_url="https://id.twitch.tv/oauth2/authorize",
            token_url="https://id.twitch.tv/oauth2/token",
            scopes=(
                "channel:manage:broadcast user:read:email chat:read chat:edit "
                "moderator:manage:chat_messages moderator:manage:banned_users"
            ),
        )

    def _customize_auth_params(self, params: dict[str, Any]) -> None:
        params["force_verify"] = "true"

    async def _fetch_extra_token_data(self, access_token: str, client_id: str) -> dict[str, Any]:
        try:
            async with create_client(timeout=10.0) as client:
                resp = await client.get(
                    "https://api.twitch.tv/helix/users",
                    headers={
                        "Client-Id": client_id,
                        "Authorization": f"Bearer {access_token}",
                    },
                )
                data = resp.json()
                if data.get("data"):
                    broadcaster_id = data["data"][0]["id"]
                    logger.info(f"Twitch: получен broadcaster_id={broadcaster_id}")
                    return {"broadcaster_id": broadcaster_id}
        except Exception as e:
            logger.error(f"Twitch: не удалось получить broadcaster_id: {e!r}")
        return {}


_handler = TwitchOAuthHandler()

async def authenticate(client_id: str, client_secret: str) -> bool:
    return await _handler.authenticate(client_id, client_secret)

async def refresh(client_id: str, client_secret: str, refresh_token: str) -> bool:
    return await _handler.refresh(client_id, client_secret, refresh_token)
