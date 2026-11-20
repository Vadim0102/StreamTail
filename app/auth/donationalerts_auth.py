from app.auth.base_oauth import BaseOAuthHandler
from app.utils.http_client import create_client
from app.utils.logger import logger


class DonationAlertsOAuthHandler(BaseOAuthHandler):
    def __init__(self) -> None:
        super().__init__(
            platform_name="DonationAlerts",
            auth_url="https://www.donationalerts.com/oauth/authorize",
            token_url="https://www.donationalerts.com/oauth/token",
            scopes="oauth-user-show oauth-donation-subscribe",
        )

    async def _fetch_extra_token_data(self, access_token: str, client_id: str) -> dict:
        try:
            async with create_client(timeout=15.0) as client:
                response = await client.get(
                    "https://www.donationalerts.com/api/v1/user/oauth",
                    headers={"Authorization": f"Bearer {access_token}"},
                )
                if response.status_code != 200:
                    logger.error(
                        "DonationAlerts: проверка OAuth-профиля завершилась "
                        f"HTTP {response.status_code}."
                    )
                    return {}
                profile = response.json().get("data", {})
                return {"user_id": str(profile.get("id") or "")}
        except Exception as exc:
            logger.error(f"DonationAlerts: не удалось получить OAuth-профиль: {exc!r}")
            return {}


_handler = DonationAlertsOAuthHandler()


async def authenticate(client_id: str, client_secret: str) -> bool:
    return await _handler.authenticate(client_id, client_secret)


async def refresh(client_id: str, client_secret: str, refresh_token: str) -> bool:
    return await _handler.refresh(client_id, client_secret, refresh_token)
