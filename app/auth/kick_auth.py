from typing import Any
from app.auth.base_oauth import BaseOAuthHandler
from app.utils.http_client import create_client
from app.utils.logger import logger


class KickOAuthHandler(BaseOAuthHandler):
    def __init__(self) -> None:
        super().__init__(
            platform_name="Kick",
            auth_url="https://id.kick.com/oauth/authorize",
            token_url="https://id.kick.com/oauth/token",
            scopes="user:read channel:read channel:write chat:write",
        )

    async def authenticate(self, client_id: str, client_secret: str) -> bool:
        # Kick требует использование PKCE протокола (S256)
        return await super().authenticate(client_id, client_secret, use_pkce=True)

    async def _fetch_extra_token_data(self, access_token: str, client_id: str) -> dict[str, Any]:
        try:
            auth_str = access_token if access_token.lower().startswith("bearer ") else f"Bearer {access_token}"
            async with create_client(timeout=10.0) as client:
                resp = await client.get(
                    "https://api.kick.com/public/v1/users",
                    headers={
                        "Authorization": auth_str,
                        "Accept": "application/json",
                    },
                )
                if resp.status_code == 200:
                    data = resp.json().get("data", [])
                    if data and isinstance(data, list):
                        user_obj = data[0]
                        u_name = user_obj.get("name") or user_obj.get("slug")
                        u_id = user_obj.get("user_id") or user_obj.get("id")

                        # Запрашиваем точный slug канала по user_id
                        if u_id:
                            ch_resp = await client.get(
                                "https://api.kick.com/public/v1/channels",
                                params={"broadcaster_user_id": u_id},
                                headers={"Authorization": auth_str, "Accept": "application/json"}
                            )
                            if ch_resp.status_code == 200:
                                ch_data = ch_resp.json().get("data", [])
                                if ch_data and isinstance(ch_data, list):
                                    real_slug = ch_data[0].get("slug")
                                    if real_slug:
                                        u_name = real_slug

                        if u_name:
                            slug_clean = str(u_name).lower()
                            logger.info(f"Kick: получен broadcaster_login={slug_clean}, broadcaster_id={u_id}")
                            return {
                                "broadcaster_login": slug_clean,
                                "broadcaster_id": str(u_id) if u_id else "",
                            }
        except Exception as e:
            logger.error(f"Kick: не удалось получить имя профиля: {e!r}")
        return {}


_handler = KickOAuthHandler()

async def authenticate(client_id: str, client_secret: str) -> bool:
    return await _handler.authenticate(client_id, client_secret)

async def refresh(client_id: str, client_secret: str, refresh_token: str) -> bool:
    return await _handler.refresh(client_id, client_secret, refresh_token)
