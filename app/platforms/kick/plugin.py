import time
import httpx
import urllib.parse
import asyncio
from app.plugins.base import BasePlugin
from app.utils.logger import logger
from app.utils import token_parser
from app.utils import http_client


def _extract_kick_metadata(ch_data: dict) -> tuple[str, str, int, bool]:
    """Извлекает (title, game, viewers, is_live) из структуры данных Kick."""
    if not isinstance(ch_data, dict):
        return "", "", 0, False

    if "data" in ch_data and isinstance(ch_data["data"], dict):
        ch_data = ch_data["data"]
    elif "data" in ch_data and isinstance(ch_data["data"], list) and ch_data["data"]:
        ch_data = ch_data["data"][0]

    stream_data = ch_data.get("livestream") or ch_data.get("stream")
    is_live = False
    viewers = 0
    title = ""
    game = ""

    if stream_data and isinstance(stream_data, dict):
        raw_live = stream_data.get("is_live")
        if raw_live is None:
            raw_live = stream_data.get("is_online")
        if raw_live is None:
            raw_live = stream_data.get("online")

        is_live = bool(raw_live) if raw_live is not None else True
        viewers = stream_data.get("viewer_count") or stream_data.get("viewers") or 0
        title = stream_data.get("session_title") or stream_data.get("title") or stream_data.get("stream_title") or ""

        cat_obj = stream_data.get("categories") or stream_data.get("category")
        if isinstance(cat_obj, list) and cat_obj:
            cat_obj = cat_obj[0]
        if isinstance(cat_obj, dict):
            game = cat_obj.get("name") or cat_obj.get("title") or ""
        elif isinstance(cat_obj, str):
            game = cat_obj

    if not title:
        title = (
            ch_data.get("stream_title") or
            ch_data.get("title") or
            ch_data.get("session_title") or
            ch_data.get("channel_description") or
            ""
        )
        if not title and isinstance(ch_data.get("previous_livestreams"), list) and ch_data["previous_livestreams"]:
            prev = ch_data["previous_livestreams"][0]
            if isinstance(prev, dict):
                title = prev.get("session_title") or prev.get("title") or ""

    if not game:
        recent_cats = ch_data.get("recent_categories", [])
        if isinstance(recent_cats, list) and recent_cats:
            first_cat = recent_cats[0]
            if isinstance(first_cat, dict):
                game = first_cat.get("name") or first_cat.get("title") or ""

    if not game:
        cat_obj = ch_data.get("category") or ch_data.get("categories")
        if isinstance(cat_obj, list) and cat_obj:
            cat_obj = cat_obj[0]
        if isinstance(cat_obj, dict):
            game = cat_obj.get("name") or cat_obj.get("title") or ""
        elif isinstance(cat_obj, str):
            game = cat_obj

    return str(title).strip(), str(game).strip(), int(viewers), is_live


def _extract_kick_thumbnail(ch_data: dict) -> str:
    if not isinstance(ch_data, dict):
        return ""
    if "data" in ch_data and isinstance(ch_data["data"], dict):
        ch_data = ch_data["data"]
    elif "data" in ch_data and isinstance(ch_data["data"], list) and ch_data["data"]:
        ch_data = ch_data["data"][0]

    stream_data = ch_data.get("livestream") or ch_data.get("stream") or {}
    if not isinstance(stream_data, dict):
        return ""
    thumbnail = stream_data.get("thumbnail_url") or stream_data.get("thumbnail")
    if isinstance(thumbnail, dict):
        thumbnail = thumbnail.get("url") or thumbnail.get("src")
    return thumbnail if isinstance(thumbnail, str) else ""


class KickPlugin(BasePlugin):
    local_chat_echo_required = True

    def __init__(self, config=None):
        super().__init__(config)
        self.client_id = self.config.get("client_id", "").strip()
        self.client_secret = self.config.get("client_secret", "").strip()

        self._BASE = "https://kick.com/api/v1"
        self._BASE_V2 = "https://kick.com/api/v2"
        self._app_token = ""
        self._app_token_expires_at = 0.0
        self._last_real_id = None
        self._cached_user_login = None
        self._sent_messages_cache = []
        # Защита от гонок: без лока при почти одновременных вызовах (например
        # scheduler.get_status() и отправка сообщения в чат) два корутина могли
        # одновременно увидеть протухший токен и оба запустить refresh с одним и
        # тем же refresh_token — второй запрос Kick вправе отклонить (или он
        # инвалидирует первый), что рискует разлогинить пользователя.
        self._token_refresh_lock = asyncio.Lock()

        from app.platforms.kick.chat import KickChatClient
        self.chat_client = KickChatClient(self)

    def get_icon_image(self):
        from PIL import Image, ImageDraw
        img = Image.new("RGBA", (14, 14), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.rounded_rectangle([1, 1, 12, 12], radius=2, fill="#53FC18")
        draw.rectangle([4, 3, 5, 10], fill="black")
        draw.rectangle([5, 6, 9, 7], fill="black")
        draw.polygon([(5, 6), (9, 3), (9, 5)], fill="black")
        draw.polygon([(5, 7), (9, 10), (9, 8)], fill="black")
        return img

    @property
    def token_data(self) -> dict:
        from app.auth.token_store import get_token
        return get_token("kick") or {}

    @property
    def token(self) -> str:
        raw_token = (
            self.get_credential_secret()
            or self.token_data.get("access_token")
            or self.config.get("token", "").strip()
        )
        return token_parser.parse_any_cookie_format(raw_token)

    @property
    def cookie_token(self) -> str:
        raw_token = (
            self.get_credential_secret()
            or self.config.get("token", "").strip()
        )
        if not raw_token or not token_parser.is_cookie_format(raw_token):
            return ""
        return token_parser.parse_any_cookie_format(raw_token)

    @property
    def chat_token(self) -> str:
        raw_token = (
            self.get_credential_secret(chat=True)
            or self.token_data.get("access_token")
            or self.config.get("token", "").strip()
        )
        return token_parser.parse_any_cookie_format(raw_token)

    @property
    def chat_cookie_token(self) -> str:
        raw_token = (
            self.get_credential_secret(chat=True)
            or self.get_credential_secret()
            or self.token_data.get("access_token")
            or self.config.get("token", "").strip()
        )
        if not raw_token or not token_parser.is_cookie_format(raw_token):
            return ""
        return token_parser.parse_any_cookie_format(raw_token)

    @property
    def is_unofficial(self) -> bool:
        return token_parser.is_cookie_format(self.token)

    @property
    def chat_is_unofficial(self) -> bool:
        return token_parser.is_cookie_format(self.chat_token)

    @property
    def broadcaster_id(self) -> str:
        """ID канала, полученный и сохранённый при официальной OAuth-авторизации Kick."""
        return str(self.token_data.get("broadcaster_id") or "").strip()

    @property
    def channel_slug(self) -> str:
        raw = self.config.get("channel", "").strip()
        if "kick.com/" in raw:
            raw = raw.split("kick.com/")[-1].split("/")[0].split("?")[0]
        if raw.startswith("@"):
            raw = raw[1:]
        if raw:
            return raw.strip().lower()

        return (self._cached_user_login or self.token_data.get("broadcaster_login") or "").strip().lower()

    @property
    def public_headers(self) -> dict:
        return {
            "Accept": "application/json",
            "Accept-Language": "en-US,en;q=0.9,ru;q=0.8",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
            "Referer": f"https://kick.com/{self.channel_slug}" if self.channel_slug else "https://kick.com/",
            "Origin": "https://kick.com"
        }

    @property
    def headers(self) -> dict:
        headers = self.public_headers.copy()
        cookie = self.cookie_token
        active_token = self.token

        # Cookie (если она задана в config["token"]) обязательно должна уходить на
        # веб-эндпоинты kick.com — это единственное, что реально обходит Cloudflare.
        # Раньше Cookie подставлялась ТОЛЬКО когда self.token сам был в формате cookie,
        # из-за чего при наличии официального OAuth-токена (self.token = access_token)
        # Cookie не отправлялась вообще, даже если она была настроена отдельно —
        # это и ломало resolve_channel_ids()/get_status() фолбэки (блок Cloudflare).
        if cookie:
            headers["Cookie"] = cookie
            xsrf = token_parser.extract_cookie(cookie, "XSRF-TOKEN")
            if xsrf:
                headers["X-XSRF-TOKEN"] = urllib.parse.unquote(xsrf)
        elif active_token and self.is_unofficial:
            # Старый режим: единственный токен в конфиге — это сама cookie-строка.
            headers["Cookie"] = active_token
            xsrf = token_parser.extract_cookie(active_token, "XSRF-TOKEN")
            if xsrf:
                headers["X-XSRF-TOKEN"] = urllib.parse.unquote(xsrf)

        if active_token and not self.is_unofficial:
            auth_str = active_token if active_token.lower().startswith("bearer ") else f"Bearer {active_token}"
            headers["Authorization"] = auth_str

        return headers

    @property
    def chat_headers(self) -> dict:
        headers = self.public_headers.copy()
        cookie = self.chat_cookie_token
        active_token = self.chat_token
        if cookie:
            headers["Cookie"] = cookie
            xsrf = token_parser.extract_cookie(cookie, "XSRF-TOKEN")
            if xsrf:
                headers["X-XSRF-TOKEN"] = urllib.parse.unquote(xsrf)
        if active_token and not self.chat_is_unofficial:
            headers["Authorization"] = (
                active_token if active_token.lower().startswith("bearer ") else f"******"
            )
        return headers

    async def _fetch_user_login(self) -> str:
        raw_cfg = self.config.get("channel", "").strip()
        if raw_cfg:
            if "kick.com/" in raw_cfg:
                raw_cfg = raw_cfg.split("kick.com/")[-1].split("/")[0].split("?")[0]
            if raw_cfg.startswith("@"):
                raw_cfg = raw_cfg[1:]
            if raw_cfg.strip():
                return raw_cfg.strip().lower()

        if self._cached_user_login:
            return self._cached_user_login

        cached_login = self.token_data.get("broadcaster_login")
        if cached_login:
            self._cached_user_login = str(cached_login).lower()
            return self._cached_user_login

        # Автоопределение никнейма по авторизованному сеансу
        headers_to_try = [self.headers, self.public_headers]
        for hdrs in headers_to_try:
            try:
                async with http_client.create_client(proxy_url=self.proxy_url, timeout=8.0) as client:
                    resp = await client.get("https://kick.com/api/v1/user", headers=hdrs)
                    if resp.status_code == 200:
                        data = resp.json()
                        slug = (
                            data.get("streamer_channel", {}).get("slug") or
                            data.get("username") or
                            data.get("slug")
                        )
                        if slug:
                            clean_slug = str(slug).lower()
                            self._cached_user_login = clean_slug
                            from app.auth.token_store import set_token
                            tdata = self.token_data
                            tdata["broadcaster_login"] = clean_slug
                            set_token("kick", tdata)
                            logger.info(f"Kick: Автоматически определено имя канала через Web API: '{clean_slug}'")
                            return clean_slug
            except Exception:
                pass

        token_val = self.token
        if token_val and not self.is_unofficial:
            try:
                auth_str = token_val if token_val.lower().startswith("bearer ") else f"Bearer {token_val}"
                async with http_client.create_client(proxy_url=self.proxy_url, timeout=8.0) as client:
                    resp = await client.get(
                        "https://api.kick.com/public/v1/users",
                        headers={"Authorization": auth_str, "Accept": "application/json"}
                    )
                    if resp.status_code == 200:
                        data = resp.json().get("data", [])
                        if data and isinstance(data, list):
                            u_obj = data[0]
                            u_name = u_obj.get("slug") or u_obj.get("name")
                            u_id = u_obj.get("user_id") or u_obj.get("id")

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
                                clean_slug = str(u_name).lower()
                                self._cached_user_login = clean_slug
                                from app.auth.token_store import set_token
                                tdata = self.token_data
                                tdata["broadcaster_login"] = clean_slug
                                set_token("kick", tdata)
                                logger.info(f"Kick: Автоматически определено имя канала через Official API: '{clean_slug}'")
                                return clean_slug
            except Exception:
                pass

        return ""

    async def _ensure_app_token_valid(self) -> str:
        # 60-секундный буфер аналогично is_token_valid() у остальных платформ,
        # чтобы не словить 401 из-за токена, протухающего "прямо во время" запроса.
        if self._app_token and time.time() < self._app_token_expires_at - 60:
            return self._app_token

        if not (self.client_id and self.client_secret):
            return ""

        async with self._token_refresh_lock:
            if self._app_token and time.time() < self._app_token_expires_at - 60:
                return self._app_token

            try:
                async with http_client.create_client(proxy_url=self.proxy_url, timeout=10) as client:
                    resp = await client.post("https://id.kick.com/oauth/token", data={
                        "grant_type": "client_credentials",
                        "client_id": self.client_id,
                        "client_secret": self.client_secret,
                    })
                    if resp.status_code == 200:
                        data = resp.json()
                        self._app_token = data["access_token"]
                        self._app_token_expires_at = time.time() + data.get("expires_in", 3600)
                        logger.info("Kick: Успешно получен фоновый App Access Token для чтения статуса.")
                        return self._app_token
            except Exception as e:
                logger.debug(f"Kick: Не удалось получить фоновый App Token: {e!r}")
        return ""

    async def _ensure_user_token_valid(self) -> bool:
        if self.is_unofficial:
            return True

        from app.auth.token_store import is_token_valid
        if is_token_valid("kick") and self.token:
            return True

        async with self._token_refresh_lock:
            if is_token_valid("kick") and self.token:
                return True

            tdata = self.token_data
            r_token = tdata.get("refresh_token")
            c_id = tdata.get("client_id") or self.client_id
            c_sec = tdata.get("client_secret")

            if r_token and c_id and c_sec:
                from app.auth import kick_auth
                logger.info("Kick: Токен пользователя истек. Попытка автоматического обновления...")
                success = await kick_auth.refresh(c_id, c_sec, r_token)
                if success:
                    return True
            return False

    async def get_status(self) -> dict:
        status = {"is_live": False, "viewers": 0, "title": "", "game": ""}
        slug = await self._fetch_user_login()
        if not slug:
            return status

        # Считаем реальную сетевую ошибку отдельно от "сервер ответил, но офлайн":
        # если НИ ОДНА попытка (официальный + все веб-фолбэки) даже не достучалась
        # до сервера, это сетевой сбой на нашей стороне, а не реальный переход
        # трансляции в оффлайн — такое нужно пробросить наверх для ретрая
        # планировщика, а не тихо выдавать дефолтный "оффлайн"-статус.
        any_response_received = False
        last_network_error = None

        # 1. Официальный API Kick (api.kick.com) — не защищён Cloudflare, приоритетный путь
        #    при наличии official OAuth-токена (без user cookies).
        await self._ensure_user_token_valid()
        app_tok = await self._ensure_app_token_valid()
        effective_token = self.token if (self.token and not self.is_unofficial) else app_tok

        if effective_token:
            try:
                async with http_client.create_client(proxy_url=self.proxy_url, timeout=10) as client:
                    resp = await client.get(
                        "https://api.kick.com/public/v1/channels",
                        params={"slug": slug},
                        headers={"Authorization": f"Bearer {effective_token}", "Accept": "application/json"}
                    )
                    any_response_received = True
                    if resp.status_code == 200:
                        data = resp.json().get("data", [])
                        if data:
                            stream_data = data[0]
                            title, game, viewers, is_live = _extract_kick_metadata(stream_data)
                            status.update({"is_live": is_live, "viewers": viewers, "title": title, "game": game})
                            status["thumbnail_url"] = _extract_kick_thumbnail(stream_data)
                            return status
                    else:
                        logger.debug(f"Kick Official API status HTTP {resp.status_code}: {resp.text[:150]}")
            except Exception as e:
                last_network_error = e
                logger.debug(f"Kick Official API status error: {e!r}")

        # 2. Фолбэк на неофициальные v2/v1 Web API kick.com (требуют cf_clearance,
        #    без реальных браузерных cookie обычно блокируются Cloudflare).
        endpoints = [
            f"https://kick.com/api/v2/channels/{slug}",
            f"https://web.kick.com/api/v1/channels/{slug}",
            f"https://kick.com/api/v1/channels/{slug}"
        ]

        for url in endpoints:
            try:
                async with http_client.create_client(proxy_url=self.proxy_url, timeout=10.0) as client:
                    resp = await client.get(url, headers=self.headers)
                    any_response_received = True
                    if resp.status_code == 200:
                        data = resp.json()
                        title, game, viewers, is_live = _extract_kick_metadata(data)
                        status.update({"is_live": is_live, "viewers": viewers, "title": title, "game": game})
                        status["thumbnail_url"] = _extract_kick_thumbnail(data)
                        return status
            except Exception as e:
                last_network_error = e
                logger.debug(f"Kick web status error ({url}): {e!r}")

        if not any_response_received and last_network_error is not None:
            raise last_network_error

        return status

    async def set_title(self, title: str) -> str:
        await self._ensure_user_token_valid()
        if not self.token and not self.cookie_token:
            return "Kick: Токен пользователя не задан — смена названия недоступна"
        slug = await self._fetch_user_login()

        auth_str = self.token if self.token.lower().startswith("bearer ") else f"Bearer {self.token}"

        if not self.is_unofficial:
            try:
                async with http_client.create_client(proxy_url=self.proxy_url, timeout=10) as client:
                    resp = await client.patch(
                        "https://api.kick.com/public/v1/channels",
                        headers={"Authorization": auth_str, "Content-Type": "application/json"},
                        json={"stream_title": title}
                    )
                    if resp.status_code in (200, 204):
                        return "Kick: Название обновлено (Official API)"
                    return f"Kick API Ошибка ({resp.status_code}): {resp.text[:150]}"
            except Exception as e:
                return f"Kick API: ошибка запроса — {e!r}"

        try:
            async with http_client.create_client(proxy_url=self.proxy_url, timeout=10) as client:
                resp = await client.put(
                    f"{self._BASE_V2}/channels/{slug}",
                    headers=self.headers,
                    json={"stream_title": title},
                )
                if resp.status_code in (200, 204):
                    return "Kick: Название обновлено (Cookies API)"
                return f"Kick Ошибка ({resp.status_code}): {resp.text[:150]}"
        except Exception as e:
            return f"Kick: Ошибка соединения — {e!r}"

    async def set_game(self, game: str) -> str:
        await self._ensure_user_token_valid()
        if not self.token and not self.cookie_token:
            return "Kick: Токен пользователя не задан — смена категории недоступна"

        category_id = await self._find_category_id(game)
        if not category_id:
            return f"Kick: категория «{game}» не найдена"

        slug = await self._fetch_user_login()
        auth_str = self.token if self.token.lower().startswith("bearer ") else f"Bearer {self.token}"

        if not self.is_unofficial:
            try:
                async with http_client.create_client(proxy_url=self.proxy_url, timeout=10) as client:
                    resp = await client.patch(
                        "https://api.kick.com/public/v1/channels",
                        headers={"Authorization": auth_str, "Content-Type": "application/json"},
                        json={"category_id": int(category_id)}
                    )
                    if resp.status_code in (200, 204):
                        return f"Kick: Категория изменена на «{game}»"
                    return f"Kick API Ошибка ({resp.status_code}): {resp.text[:150]}"
            except Exception as e:
                return f"Kick: ошибка — {e!r}"

        try:
            async with http_client.create_client(proxy_url=self.proxy_url, timeout=10) as client:
                resp = await client.put(
                    f"{self._BASE_V2}/channels/{slug}",
                    headers=self.headers,
                    json={"category_id": int(category_id)},
                )
                if resp.status_code in (200, 204):
                    return f"Kick: Категория изменена на «{game}»"
                return f"Kick Ошибка ({resp.status_code}): {resp.text[:150]}"
        except Exception as e:
            return f"Kick: ошибка сетевая — {e!r}"

    async def _find_category_id(self, game: str) -> int | None:
        app_tok = await self._ensure_app_token_valid()
        effective_token = self.token if (self.token and not self.is_unofficial) else app_tok

        if effective_token:
            try:
                async with http_client.create_client(proxy_url=self.proxy_url, timeout=10) as client:
                    resp = await client.get(
                        "https://api.kick.com/public/v2/categories",
                        params={"name": game},
                        headers={"Authorization": f"Bearer {effective_token}", "Accept": "application/json"}
                    )
                    if resp.status_code == 200:
                        items = resp.json().get("data", [])
                        if items:
                            return items[0].get("id")
            except Exception as e:
                logger.debug(f"Kick (Официальный поиск категорий): Ошибка: {e!r}")

        try:
            async with http_client.create_client(proxy_url=self.proxy_url, timeout=10) as client:
                resp = await client.get(
                    f"{self._BASE}/categories",
                    params={"name": game},
                    headers=self.public_headers,
                )
                if resp.status_code == 200:
                    items = resp.json()
                    if isinstance(items, list) and items:
                        return items[0].get("id")
        except Exception as e:
            logger.debug(f"Kick (Публичный поиск категорий): ошибка: {e!r}")

        return None

    async def start_chat_listener(self):
        await self.chat_client.start()

    async def stop_chat_listener(self):
        await self.chat_client.stop()

    async def send_chat_message(self, text: str, reply_parent_msg_id: str = None) -> bool:
        return await self.chat_client.send_message(text, reply_parent_msg_id=reply_parent_msg_id)

    def register_sent_echo(self, echo_id: str, text: str = ""):
        if self._last_real_id:
            from app.core.service_container import container
            bus = container.get("event_bus")
            if bus:
                bus.emit("chat.message_id_updated", {
                    "platform": self.instance_id,
                    "old_id": echo_id,
                    "new_id": self._last_real_id
                })
            self._last_real_id = None
