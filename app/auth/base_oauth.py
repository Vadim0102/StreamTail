import base64
import hashlib
import secrets
import time
import webbrowser
from abc import ABC, abstractmethod
from typing import Any
from urllib.parse import urlencode

from app.auth.oauth_server import wait_for_oauth_code
from app.auth.token_store import set_token
from app.utils.http_client import create_client
from app.utils.log_redact import redact_dict
from app.utils.logger import logger


class BaseOAuthHandler(ABC):
    """Базовый абстрактный класс для всех OAuth 2.0 интеграций."""

    REDIRECT_URI = "http://localhost:19234/callback"
    PORT = 19234

    def __init__(self, platform_name: str, auth_url: str, token_url: str, scopes: str = ""):
        self.platform_name = platform_name
        self.auth_url = auth_url
        self.token_url = token_url
        self.scopes = scopes

    def _generate_pkce(self) -> tuple[str, str]:
        """Генерация пары Code Verifier и Code Challenge для протокола PKCE (S256)."""
        verifier = secrets.token_urlsafe(64)
        sha256_hash = hashlib.sha256(verifier.encode("utf-8")).digest()
        challenge = base64.urlsafe_b64encode(sha256_hash).decode("utf-8").rstrip("=")
        return verifier, challenge

    async def authenticate(self, client_id: str, client_secret: str, use_pkce: bool = False) -> bool:
        state = secrets.token_urlsafe(16)
        verifier, challenge = (None, None)

        params: dict[str, Any] = {
            "client_id": client_id,
            "redirect_uri": self.REDIRECT_URI,
            "response_type": "code",
            "state": state,
        }

        if self.scopes:
            params["scope"] = self.scopes

        if use_pkce:
            verifier, challenge = self._generate_pkce()
            params["code_challenge"] = challenge
            params["code_challenge_method"] = "S256"

        self._customize_auth_params(params)

        url = f"{self.auth_url}?{urlencode(params)}"
        logger.info(f"{self.platform_name}: открываем браузер для авторизации...")
        webbrowser.open(url)

        result = await wait_for_oauth_code(port=self.PORT)
        if not result or not result.get("code"):
            logger.error(f"{self.platform_name}: код авторизации не получен.")
            return False

        if result.get("state") != state:
            logger.error(f"{self.platform_name}: Ошибка безопасности CSRF: параметр state не совпадает.")
            return False

        return await self.exchange_code(client_id, client_secret, result["code"], code_verifier=verifier)

    def _customize_auth_params(self, params: dict[str, Any]) -> None:
        """Переопределяется плагинами для добавления специфичных параметров URL (например access_type=offline)."""
        pass

    async def exchange_code(
        self, client_id: str, client_secret: str, code: str, code_verifier: str | None = None
    ) -> bool:
        payload = {
            "grant_type": "authorization_code",
            "client_id": client_id,
            "client_secret": client_secret,
            "code": code,
            "redirect_uri": self.REDIRECT_URI,
        }
        if code_verifier:
            payload["code_verifier"] = code_verifier

        try:
            async with create_client(timeout=15.0) as client:
                resp = await client.post(self.token_url, data=payload)
                resp.raise_for_status()
                data = resp.json()

            access_token = data.get("access_token")
            if not access_token:
                # Логируем ответ сервера с замаскированными чувствительными полями:
                # даже при отсутствующем access_token ответ может содержать
                # refresh_token/id_token или другие данные, которые не должны
                # оседать в открытом виде в файле логов.
                logger.error(f"{self.platform_name}: Сервер не вернул access_token. Ответ: {redact_dict(data)}")
                return False

            expires_in = data.get("expires_in", 3600)
            token_payload = {
                "access_token": access_token,
                "refresh_token": data.get("refresh_token", ""),
                "expires_at": int(time.time()) + expires_in,
                "client_id": client_id,
                "client_secret": client_secret,
            }

            extra_data = await self._fetch_extra_token_data(access_token, client_id)
            token_payload.update(extra_data)

            set_token(self.platform_name.lower(), token_payload)
            logger.info(f"{self.platform_name}: Авторизация успешно завершена!")
            return True

        except Exception as e:
            logger.error(f"{self.platform_name}: ошибка обмена кода авторизации: {e!r}")
            return False

    async def refresh(self, client_id: str, client_secret: str, refresh_token: str) -> bool:
        try:
            async with create_client(timeout=15.0) as client:
                resp = await client.post(
                    self.token_url,
                    data={
                        "client_id": client_id,
                        "client_secret": client_secret,
                        "grant_type": "refresh_token",
                        "refresh_token": refresh_token,
                    },
                )
                resp.raise_for_status()
                data = resp.json()

            from app.auth.token_store import get_token
            existing = get_token(self.platform_name.lower()) or {}
            set_token(
                self.platform_name.lower(),
                {
                    **existing,
                    "access_token": data["access_token"],
                    "refresh_token": data.get("refresh_token", refresh_token),
                    "expires_at": int(time.time()) + data.get("expires_in", 3600),
                },
            )
            logger.info(f"{self.platform_name}: токен успешно обновлен (refresh).")
            return True
        except Exception as e:
            logger.error(f"{self.platform_name}: ошибка автоматического обновления токена: {e!r}")
            return False

    async def _fetch_extra_token_data(self, access_token: str, client_id: str) -> dict[str, Any]:
        return {}
