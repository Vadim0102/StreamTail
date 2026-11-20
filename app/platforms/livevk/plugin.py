import json
import re
import os
import time
import mimetypes
import urllib.parse
import httpx
from app.plugins.base import BasePlugin
from app.auth.token_store import get_token, set_token
from app.utils import token_parser
from app.utils.logger import logger
from app.utils import http_client


def _clean_header_value(val: str) -> str:
    if not val:
        return ""
    return str(val).replace("\r", "").replace("\n", " ").strip()


class LiveVKPlugin(BasePlugin):
    def __init__(self, config=None):
        super().__init__(config)
        self.api_base = "https://api.live.vkvideo.ru/v1"
        self._last_real_id = None
        self._sent_messages_cache = []
        self._working_chat_url = None
        self._cached_owner_id = None

        from app.platforms.livevk.chat import LiveVKChatClient
        self.chat_client = LiveVKChatClient(self)

    def get_icon_image(self):
        from PIL import Image, ImageDraw

        img = Image.new("RGBA", (14, 14), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)

        draw.ellipse([1, 1, 12, 12], fill="#0077FF")
        draw.polygon([(5, 4), (10, 7), (5, 10)], fill="white")
        draw.arc([0, 0, 13, 13], 300, 60, fill="#00FF88", width=2)

        return img

    @property
    def token_data(self):
        return get_token("livevk") or {}

    @property
    def token(self):
        config_token = self.raw_token_config
        if not config_token:
            return self.token_data.get("access_token") or ""

        if token_parser.is_cookie_format(config_token):
            cleaned_cookies = token_parser.parse_any_cookie_format(config_token)
            auth_cookie = token_parser.extract_cookie(cleaned_cookies, "auth")
            if auth_cookie:
                token_val = token_parser.parse_local_storage(auth_cookie, "accessToken")
                if token_val:
                    return token_val
            token_val = token_parser.extract_cookie(cleaned_cookies, "accessToken")
            if token_val:
                return token_val

        parsed = token_parser.parse_local_storage(config_token, "accessToken")
        if parsed:
            return parsed

        return config_token

    @property
    def raw_token_config(self) -> str:
        return (
            self.get_credential_secret()
            or self.config.get("token", "").strip()
            or self.token_data.get("access_token", "")
        )

    @property
    def raw_chat_token_config(self) -> str:
        return self.get_credential_secret(chat=True) or self.raw_token_config

    @property
    def client_id(self):
        config_token = self.raw_token_config

        if token_parser.is_cookie_format(config_token):
            cleaned_cookies = token_parser.parse_any_cookie_format(config_token)
            cid = token_parser.extract_cookie(cleaned_cookies, "_clientId") or \
                  token_parser.extract_cookie(cleaned_cookies, "clientId")
            if cid:
                return cid

        parsed_cid = token_parser.parse_local_storage(config_token, "clientId")
        if parsed_cid:
            return parsed_cid

        config_cid = (
            self.get_credential_value("client_id")
            or self.config.get("client_id", "")
        ).strip()
        if config_cid:
            return config_cid

        db_cid = self.token_data.get("client_id")
        if db_cid:
            return db_cid

        return "vkplay.live"

    @property
    def owner_id(self) -> str:
        raw = self.config.get("owner_id", "").strip() or self.config.get("channel", "").strip()
        if not raw:
            raw = self._cached_owner_id or self.token_data.get("owner_id") or self.token_data.get("broadcaster_name") or ""
        if not raw:
            return ""
        if "live.vkvideo.ru/" in raw:
            raw = raw.split("live.vkvideo.ru/")[-1].split("/")[0].split("?")[0]
        elif "vkplay.live/" in raw:
            raw = raw.split("vkplay.live/")[-1].split("/")[0].split("?")[0]
        elif "vk.video/" in raw:
            raw = raw.split("vk.video/")[-1].split("/")[0].split("?")[0]
        if raw.startswith("@"):
            raw = raw[1:]
        return raw.strip().lower()

    @property
    def headers(self):
        hdrs = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
            "Accept": "application/json",
            "X-App": "streams_web"
        }
        active_token = self.token
        raw_cfg = self.raw_token_config

        if active_token:
            hdrs["Authorization"] = f"Bearer {_clean_header_value(active_token)}"

        if token_parser.is_cookie_format(raw_cfg):
            hdrs["Cookie"] = _clean_header_value(token_parser.parse_any_cookie_format(raw_cfg))

        active_client_id = self.client_id
        if active_client_id:
            hdrs["X-From-Id"] = _clean_header_value(active_client_id)

        return hdrs

    @property
    def chat_headers(self):
        raw_cfg = self.raw_chat_token_config
        headers = dict(self.headers)
        if raw_cfg != self.raw_token_config:
            active_token = self._parse_access_token(raw_cfg)
            if active_token:
                headers["Authorization"] = f"Bearer {_clean_header_value(active_token)}"
            else:
                headers.pop("Authorization", None)
            if token_parser.is_cookie_format(raw_cfg):
                cookies = token_parser.parse_any_cookie_format(raw_cfg)
                headers["Cookie"] = _clean_header_value(cookies)
                client_id = token_parser.extract_cookie(cookies, "_clientId") or \
                    token_parser.extract_cookie(cookies, "clientId")
                if client_id:
                    headers["X-From-Id"] = _clean_header_value(client_id)
        return headers

    @staticmethod
    def _parse_access_token(config_token: str) -> str:
        if token_parser.is_cookie_format(config_token):
            cleaned_cookies = token_parser.parse_any_cookie_format(config_token)
            auth_cookie = token_parser.extract_cookie(cleaned_cookies, "auth")
            if auth_cookie:
                token = token_parser.parse_local_storage(auth_cookie, "accessToken")
                if token:
                    return token
            token = token_parser.extract_cookie(cleaned_cookies, "accessToken")
            if token:
                return token
        return token_parser.parse_local_storage(config_token, "accessToken") or config_token

    async def _auto_fetch_user_profile(self) -> str:
        if self._cached_owner_id:
            return self._cached_owner_id

        raw_cfg = self.raw_token_config
        if raw_cfg:
            unquoted_cfg = urllib.parse.unquote(raw_cfg)
            m_nick = (
                re.search(r'"nick"\s*:\s*"([^"]+)"', unquoted_cfg, re.IGNORECASE) or
                re.search(r'"displayName"\s*:\s*"([^"]+)"', unquoted_cfg, re.IGNORECASE) or
                re.search(r'"owner_id"\s*:\s*"([^"]+)"', unquoted_cfg, re.IGNORECASE) or
                re.search(r'owner_id=([^;]+)', unquoted_cfg, re.IGNORECASE)
            )
            if m_nick:
                extracted = m_nick.group(1).strip().lower()
                if extracted and extracted not in ("null", "undefined", "true", "false"):
                    self._cached_owner_id = extracted
                    self.config["owner_id"] = extracted
                    from app.auth.token_store import set_token
                    tdata = self.token_data
                    tdata["owner_id"] = extracted
                    set_token("livevk", tdata)
                    logger.info(f"VK Live: Извлечен Owner ID из кук: '{extracted}'")
                    return extracted

        urls = [
            f"{self.api_base}/user/me",
            f"{self.api_base}/user",
            f"{self.api_base}/blog/me",
            f"{self.api_base}/channel/me",
            f"{self.api_base}/channel"
        ]

        try:
            async with http_client.create_client(proxy_url=self.proxy_url, timeout=15.0) as client:
                for url in urls:
                    resp = await client.get(url, headers=self.headers)
                    if resp.status_code == 200:
                        data = resp.json()
                        if isinstance(data, dict):
                            nick = (
                                data.get("nick") or
                                data.get("displayName") or
                                data.get("blog", {}).get("nick") or
                                data.get("channel", {}).get("id") or
                                data.get("id") or
                                (data.get("data", {}).get("nick") if isinstance(data.get("data"), dict) else None)
                            )
                            if nick:
                                nick_str = str(nick).lower()
                                self._cached_owner_id = nick_str
                                self.config["owner_id"] = nick_str
                                from app.auth.token_store import set_token
                                tdata = self.token_data
                                tdata["owner_id"] = nick_str
                                set_token("livevk", tdata)
                                logger.info(f"VK Live: Определен Owner ID через API: '{nick_str}'")
                                return nick_str
        except Exception as e:
            logger.debug(f"VK Live: ошибка автоопределения профиля: {e!r}")

        return ""

    async def get_status(self):
        status = {
            "is_live": False,
            "viewers": 0,
            "title": "",
            "game": "",
            "likes": 0,
            "needs_publish": False
        }

        if not self.owner_id:
            await self._auto_fetch_user_profile()

        if not self.owner_id:
            return status

        try:
            async with http_client.create_client(proxy_url=self.proxy_url) as client:
                url = f"{self.api_base}/blog/{self.owner_id}/public_video_stream"
                resp = await client.get(url, headers=self.headers)

                likes_count = 0

                if resp.status_code == 200:
                    data = resp.json()
                    stream_data = data.get("data")
                    has_active_stream = (isinstance(stream_data, list) and len(stream_data) > 0) or (isinstance(stream_data, dict) and stream_data)

                    is_live = bool(
                        has_active_stream or
                        data.get("isOnline") or
                        data.get("is_online") or
                        data.get("isLive") or
                        data.get("status") in ("live", "active", "started", "online")
                    )

                    title = data.get("title") or ""
                    category_data = data.get("category") or {}
                    game = category_data.get("title") or ""
                    count_data = data.get("count") or {}
                    viewers = count_data.get("viewers") or 0
                    likes_count = count_data.get("likes") or count_data.get("likesCount") or 0

                    if has_active_stream:
                        first_s = stream_data[0] if isinstance(stream_data, list) else stream_data
                        if isinstance(first_s, dict):
                            if not title:
                                title = first_s.get("title") or ""
                            if not game:
                                game = first_s.get("category", {}).get("title") or ""
                            if not viewers:
                                viewers = first_s.get("count", {}).get("viewers") or first_s.get("viewers") or 0
                            if not likes_count:
                                likes_count = (
                                    first_s.get("count", {}).get("likes") or
                                    first_s.get("count", {}).get("likesCount") or
                                    first_s.get("likesCount") or 0
                                )

                    status.update({
                        "is_live": is_live,
                        "viewers": viewers,
                        "title": str(title).strip(),
                        "game": str(game).strip(),
                        "likes": likes_count,
                        "needs_publish": True
                    })

                try:
                    stats_url = f"{self.api_base}/channel/{self.owner_id}/manage/stream/slot/default/statistics"
                    stats_resp = await client.get(stats_url, headers=self.headers)
                    if stats_resp.status_code == 200:
                        stats_json = stats_resp.json()
                        stream_counts = stats_json.get("data", {}).get("stream", {}).get("counts", {})
                        if isinstance(stream_counts, dict):
                            c_likes = stream_counts.get("likesCount")
                            if c_likes is not None:
                                status["likes"] = int(c_likes)
                except Exception as ex_stats:
                    logger.debug(f"VK Live: ошибка получения статистики лайков: {ex_stats!r}")

        except Exception as e:
            err_text = "Таймаут соединения" if "Timeout" in type(e).__name__ else f"{e!r}"
            logger.debug(f"Ошибка статуса VK: {err_text}")
            raise

        return status

    async def _update_stream_info(self, title: str = None, category_id: str = None) -> str:
        current_title = ""
        current_cat_id = ""

        if title is None or category_id is None:
            status = await self.get_status()
            if title is None:
                current_title = status.get("title") or ""
            if category_id is None:
                current_game = status.get("game") or ""
                if current_game:
                    current_cat_id = await self._find_category_id(current_game)

        final_title = title if title is not None else current_title
        final_cat_id = category_id if category_id is not None else current_cat_id

        payload = {}
        if final_title:
            title_block = [
                {
                    "type": "text",
                    "content": json.dumps([final_title, "unstyled", []], ensure_ascii=False),
                    "modificator": ""
                }
            ]
            payload["title_data"] = json.dumps(title_block, ensure_ascii=False)

        if final_cat_id:
            payload["category_id"] = final_cat_id

        if not payload:
            return "VK Live: Нет данных для обновления"

        async with http_client.create_client(proxy_url=self.proxy_url, timeout=10.0) as client:
            url = f"{self.api_base}/channel/{self.owner_id}/manage/stream"
            resp = await client.put(url, headers=self.headers, data=payload)
            if resp.status_code in (200, 204):
                return "VK Live: Данные трансляции успешно сохранены"
            return f"VK Ошибка ({resp.status_code}): {resp.text}"

    async def upload_thumbnail(self, image_path: str) -> str:
        if not self.token:
            return "VK Live: Нет токена авторизации"
        if not self.owner_id:
            await self._auto_fetch_user_profile()
        if not self.owner_id:
            return "VK Live: Не задан Owner ID"
        if not os.path.exists(image_path):
            return f"VK Live: Файл обложки '{image_path}' не найден"

        try:
            with open(image_path, "rb") as f:
                file_bytes = f.read()

            upload_url = "https://api.live.vkvideo.ru/v1/media_data/image/?container_type=channel_stream_slot_cover_image"

            async with http_client.create_client(proxy_url=self.proxy_url, timeout=30.0) as client:
                # 1. Шаг 1: Загрузка изображения в сервис media_data (из HAR файла)
                raw_headers = dict(self.headers)
                raw_headers["Content-Type"] = "application/x-www-form-urlencoded"
                raw_headers["Content-Length"] = str(len(file_bytes))

                resp = await client.post(upload_url, headers=raw_headers, content=file_bytes)
                if resp.status_code != 200:
                    return f"VK Live: Ошибка загрузки картинки ({resp.status_code}): {resp.text[:100]}"

                image_data = resp.json()
                image_id = image_data.get("id")
                if not image_id:
                    return "VK Live: Сервер не вернул ID загруженного изображения"

                # 2. Шаг 2: Привязка image_id к слоту трансляции канала (из HAR файла)
                slot_url = f"{self.api_base}/channel/{self.owner_id}/manage/stream/slot/0"
                slot_payload = {
                    "cover_image_id": image_id,
                    "slot_url": "default",
                    "use_stream_preview_mode": "true"
                }

                slot_headers = dict(self.headers)
                slot_headers["Content-Type"] = "application/x-www-form-urlencoded"

                slot_resp = await client.put(slot_url, headers=slot_headers, data=slot_payload)
                if slot_resp.status_code in (200, 201, 204):
                    return "VK Live: Обложка трансляции успешно обновлена!"

                return f"VK Live: Ошибка привязки обложки ({slot_resp.status_code}): {slot_resp.text[:100]}"

        except Exception as e:
            logger.exception(f"VK Live upload_thumbnail exception: {e!r}")
            return f"VK Live Исключение при загрузке обложки: {e!r}"

    async def set_title(self, title: str) -> str:
        if not self.token:
            return "VK Live: Нет токена авторизации. Скопируйте куки или Local Storage VK!"
        if not self.owner_id:
            await self._auto_fetch_user_profile()
        if not self.owner_id:
            return "VK Live: Не задан Owner ID (ID или имя канала)"

        try:
            return await self._update_stream_info(title=title)
        except Exception as e:
            return f"VK Live Исключение: {e!r}"

    async def set_game(self, game: str) -> str:
        if not self.token:
            return "VK Live: Нет токена авторизации. Скопируйте куки или Local Storage VK!"
        if not self.owner_id:
            await self._auto_fetch_user_profile()
        if not self.owner_id:
            return "VK Live: Не задан Owner ID (ID или имя канала)"

        try:
            category_id = await self._find_category_id(game)
            if not category_id:
                return f"VK Live: Игра '{game}' не найдена в каталоге VK."

            return await self._update_stream_info(category_id=category_id)
        except Exception as e:
            return f"VK Live Исключение: {e!r}"

    async def _find_category_id(self, game: str) -> str | None:
        try:
            async with http_client.create_client(proxy_url=self.proxy_url, timeout=10.0) as client:
                cat_url = f"{self.api_base}/public_video_stream/category/"
                cat_resp = await client.get(cat_url, params={"search": game})

                if cat_resp.status_code == 200:
                    items = cat_resp.json().get("data", [])
                    if items:
                        return items[0].get("id")
        except Exception:
            pass
        return None

    async def publish_stream(self) -> str:
        if not self.token:
            return "VK Live: Нет токена авторизации"
        if not self.owner_id:
            await self._auto_fetch_user_profile()
        if not self.owner_id:
            return "VK Live: Не задан Owner ID"

        try:
            async with http_client.create_client(proxy_url=self.proxy_url, timeout=10.0) as client:
                url = f"{self.api_base}/channel/{self.owner_id}/manage/stream"
                payload = {
                    "publish": "1",
                    "access_status": "public",
                    "is_private": "0"
                }
                resp = await client.put(url, headers=self.headers, data=payload)
                if resp.status_code in (200, 204):
                    return "VK Live: Стрим успешно опубликован!"
                return f"VK Live Ошибка публикации ({resp.status_code}): {resp.text}"
        except Exception as e:
            return f"VK Live Исключение при публикации: {e!r}"

    async def start_chat_listener(self):
        await self.chat_client.start()

    async def stop_chat_listener(self):
        await self.chat_client.stop()

    async def _fetch_user_login(self) -> str:
        cached_name = self.token_data.get("broadcaster_name")
        if cached_name:
            return cached_name

        if not self.owner_id:
            await self._auto_fetch_user_profile()

        try:
            async with http_client.create_client(proxy_url=self.proxy_url, timeout=10.0) as client:
                url = f"{self.api_base}/blog/{self.owner_id}/public_video_stream"
                resp = await client.get(url, headers=self.headers)
                if resp.status_code == 200:
                    data = resp.json()
                    author_nick = (
                        data.get("author", {}).get("displayName") or
                        data.get("author", {}).get("nick") or
                        data.get("channel", {}).get("title")
                    )
                    if author_nick:
                        tdata = self.token_data
                        tdata["broadcaster_name"] = author_nick
                        set_token("livevk", tdata)
                        return author_nick
        except Exception:
            pass

        return self.owner_id

    async def send_chat_message(self, text: str, reply_parent_msg_id: str = None) -> bool:
        return await self.chat_client.send_message(text, reply_to_id=reply_parent_msg_id)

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

    async def ban_chat_user(self, user_id: str, reason: str = "", duration: int = None) -> bool:
        if not self.token:
            return False
        if duration:
            return await self.chat_client.mute_user(user_id, duration_seconds=duration, reason=reason)
        return await self.chat_client.ban_user(user_id, reason=reason)

    async def delete_chat_message(self, message_id: str) -> bool:
        return await self.chat_client.delete_message(message_id)

    async def pin_chat_message(self, message_id: str, duration: int = None) -> bool:
        return await self.chat_client.pin_message(message_id)
