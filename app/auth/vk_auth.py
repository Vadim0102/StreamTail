import time
import secrets
import webbrowser
from urllib.parse import urlencode

from app.auth.oauth_server import wait_for_oauth_code
from app.auth.token_store import set_token
from app.utils.logger import logger

REDIRECT_URI = "http://localhost:19234/callback"
SCOPES = "channel:stream:settings"
PORT = 19234


async def authenticate(client_id: str, client_secret: str) -> bool:
    auth_url = "https://auth.live.vkvideo.ru/app/oauth2/authorize"
    state = secrets.token_urlsafe(16)
    params = {
        "client_id": client_id,
        "redirect_uri": REDIRECT_URI,
        "response_type": "token",
        "scope": SCOPES,
        "state": state
    }
    url = f"{auth_url}?{urlencode(params)}"
    logger.info("VK Live: открываем браузер для авторизации...")
    webbrowser.open(url)

    result = await wait_for_oauth_code(port=PORT)
    if not result:
        logger.error("VK Live: не удалось получить данные авторизации.")
        return False

    # Защита от CSRF-атак
    if result.get("state") != state:
        logger.error("VK Live: Ошибка безопасности OAuth: параметр state не совпадает.")
        return False

    if result.get("access_token"):
        raw_expires = result.get("expires_in")
        try:
            expires_in = int(raw_expires) if raw_expires else 0
        except Exception:
            expires_in = 0

        set_token("livevk", {
            "access_token": result["access_token"],
            "refresh_token": "",
            "expires_at": (int(time.time()) + expires_in) if expires_in > 0 else 0,
            "client_id": client_id,
            "client_secret": client_secret,
        })
        logger.info("VK Live: Авторизация успешна!")
        return True

    logger.error("VK Live: платформа не вернула токен.")
    return False

async def refresh(client_id: str, client_secret: str, refresh_token: str) -> bool:
    return False
