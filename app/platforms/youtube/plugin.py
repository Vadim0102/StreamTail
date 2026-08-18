import re
import asyncio
from app.plugins.base import BasePlugin
from app.auth.token_store import get_token, is_token_valid
from app.utils.logger import logger
from app.utils import http_client

from app.platforms.youtube.client import YouTubeApiClient
from app.platforms.youtube.chat import YouTubeChatClient


def extract_youtube_id(raw: str) -> str:
    if not raw:
        return ""
    raw = raw.strip()

    if "watch?v=" in raw:
        match = re.search(r'v=([a-zA-Z0-9_-]{11})', raw)
        if match:
            return match.group(1)

    if "youtu.be/" in raw:
        match = re.search(r'youtu\.be/([a-zA-Z0-9_-]{11})', raw)
        if match:
            return match.group(1)

    if "/live/" in raw and not raw.endswith("/live"):
        match = re.search(r'/live/([a-zA-Z0-9_-]{11})', raw)
        if match:
            return match.group(1)

    if "/embed/" in raw:
        match = re.search(r'/embed/([a-zA-Z0-9_-]{11})', raw)
        if match:
            return match.group(1)

    if len(raw) == 11 and re.match(r'^[a-zA-Z0-9_-]{11}$', raw):
        return raw

    return raw


async def resolve_youtube_live_from_url(url_or_handle: str) -> str:
    if not url_or_handle:
        return ""

    extracted = extract_youtube_id(url_or_handle)
    if len(extracted) == 11 and "/" not in extracted and not extracted.startswith("@"):
        return extracted

    channel_url = url_or_handle.strip()
    if not channel_url.startswith("http"):
        if channel_url.startswith("@"):
            channel_url = f"https://www.youtube.com/{channel_url}/live"
        else:
            channel_url = f"https://www.youtube.com/@{channel_url}/live"
    elif not channel_url.endswith("/live") and "@" in channel_url:
        channel_url = channel_url.rstrip("/") + "/live"

    try:
        async with http_client.create_client(timeout=10.0) as client:
            resp = await client.get(channel_url, headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
                "Accept-Language": "en-US,en;q=0.9"
            }, follow_redirects=True)
            if resp.status_code == 200:
                final_url = str(resp.url)
                if "watch?v=" in final_url:
                    match = re.search(r'v=([a-zA-Z0-9_-]{11})', final_url)
                    if match:
                        return match.group(1)

                patterns = [
                    r'"videoId"\s*:\s*"([a-zA-Z0-9_-]{11})"',
                    r'href="https://www\.youtube\.com/watch\?v=([a-zA-Z0-9_-]{11})"',
                    r'<link\s+rel="canonical"\s+href="https://www\.youtube\.com/watch\?v=([a-zA-Z0-9_-]{11})"',
                    r'<meta\s+property="og:url"\s+content="https://www\.youtube\.com/watch\?v=([a-zA-Z0-9_-]{11})"',
                    r'"LIVE_PLAYBACK"[^}]*"videoId"\s*:\s*"([a-zA-Z0-9_-]{11})"',
                    r'"currentVideoEndpoint"[^}]*"videoId"\s*:\s*"([a-zA-Z0-9_-]{11})"',
                ]
                for pat in patterns:
                    match = re.search(pat, resp.text)
                    if match:
                        return match.group(1)
    except Exception as e:
        logger.debug(f"YouTube: ошибка определения live video_id по ссылке {url_or_handle}: {e!r}")

    return ""


class YouTubePlugin(BasePlugin):
    def __init__(self, config=None):
        super().__init__(config)
        self.api_client = YouTubeApiClient(self)
        self.chat_client = YouTubeChatClient(self)

        self._last_real_id = None
        self._sent_messages_cache = []
        self._chat_history_cache = {}
        self._token_refresh_lock = asyncio.Lock()
        self._auto_broadcast_id = ""

    def get_icon_image(self):
        from PIL import Image, ImageDraw

        img = Image.new("RGBA", (14, 14), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)

        draw.rounded_rectangle([0, 2, 13, 11], radius=3, fill="#FF0000")
        draw.polygon([(5, 4), (10, 7), (5, 10)], fill="#FFFFFF")

        return img

    @property
    def token_data(self):
        return get_token("youtube") or {}

    @property
    def token(self):
        return self.token_data.get("access_token")

    @property
    def broadcast_id(self) -> str:
        # 1. Проверяем, есть ли уже готовый точный 11-символьный ID
        for candidate in [
            self.token_data.get("broadcast_id"),
            self.config.get("broadcast_id"),
            getattr(self, "_auto_broadcast_id", ""),
        ]:
            if candidate:
                ext = extract_youtube_id(str(candidate))
                if len(ext) == 11 and "/" not in ext and not ext.startswith("@"):
                    return ext

        # 2. Иначе возвращаем сырое значение (хэндл или URL) для дальнейшего резолва
        raw = (
            self.config.get("broadcast_id")
            or self.config.get("channel")
            or self.token_data.get("broadcast_id")
            or getattr(self, "_auto_broadcast_id", "")
            or ""
        )
        return extract_youtube_id(raw)

    async def _ensure_token_valid(self) -> bool:
        if is_token_valid("youtube"):
            return True

        async with self._token_refresh_lock:
            if is_token_valid("youtube"):
                return True

            tdata = self.token_data
            r_token = tdata.get("refresh_token")
            c_id = tdata.get("client_id") or self.config.get("client_id", "")
            c_sec = tdata.get("client_secret") or self.config.get("client_secret", "")

            if r_token and c_id and c_sec:
                from app.auth import youtube_auth
                logger.info("YouTube: токен истек. Выполняем автоматический refresh...")
                return await youtube_auth.refresh(c_id, c_sec, r_token)
            return False

    async def _force_token_refresh(self) -> bool:
        async with self._token_refresh_lock:
            if is_token_valid("youtube"):
                return True

            tdata = self.token_data
            r_token = tdata.get("refresh_token")
            c_id = tdata.get("client_id") or self.config.get("client_id", "")
            c_sec = tdata.get("client_secret") or self.config.get("client_secret", "")

            if r_token and c_id and c_sec:
                from app.auth import youtube_auth
                logger.info("YouTube: Инициировано принудительное обновление токена (OAuth refresh)...")
                return await youtube_auth.refresh(c_id, c_sec, r_token)
            return False

    async def get_status(self):
        broadcast_id = self.broadcast_id

        if "/" in broadcast_id or broadcast_id.startswith("@") or len(broadcast_id) != 11:
            resolved = await resolve_youtube_live_from_url(broadcast_id)
            if resolved and len(resolved) == 11 and "/" not in resolved:
                broadcast_id = resolved
                self._auto_broadcast_id = resolved

        if not broadcast_id or len(broadcast_id) != 11:
            if not self.token:
                return {"is_live": False, "viewers": 0, "title": "", "game": ""}
            await self._ensure_token_valid()
            try:
                from app.auth.youtube_auth import _fetch_broadcast_id
                bid = await _fetch_broadcast_id(self.token)
                if bid and len(bid) == 11:
                    broadcast_id = bid
                    self._auto_broadcast_id = bid
                else:
                    return {"is_live": False, "viewers": 0, "title": "", "game": ""}
            except Exception as e:
                logger.debug(f"YouTube Plugin: ошибка автоопределения broadcast_id: {e!r}")
                return {"is_live": False, "viewers": 0, "title": "", "game": ""}

        if self.token:
            await self._ensure_token_valid()

        try:
            status = await self.api_client.fetch_status(broadcast_id)
        except Exception as e:
            err_text = "Таймаут соединения" if "Timeout" in type(e).__name__ else f"{e!r}"
            logger.debug(f"YouTube: ошибка get_status: {err_text}")
            raise

        return status

    async def get_last_stream_settings(self) -> dict:
        if not self.token:
            return {"found": False, "error": "Нет токена авторизации"}
        await self._ensure_token_valid()
        return await self.api_client.get_last_broadcast_details()

    async def edit_stream_details(self, broadcast_id: str, title: str = None, category_id: str = None, description: str = None, privacy: str = None) -> str:
        if not self.token:
            return "YouTube: Нет токена авторизации"
        await self._ensure_token_valid()
        return await self.api_client.edit_broadcast(broadcast_id, title=title, category_id=category_id, description=description, privacy=privacy)

    async def get_broadcasts(self) -> list:
        if not self.token:
            return []
        await self._ensure_token_valid()
        return await self.api_client.fetch_broadcasts()

    async def get_live_streams(self) -> list:
        if not self.token:
            return []
        await self._ensure_token_valid()
        return await self.api_client.fetch_live_streams()

    async def set_title(self, title: str) -> str:
        if not self.token:
            return "YouTube: Нет токена"
        await self._ensure_token_valid()
        bid = await self.chat_client._resolve_broadcast_id()
        if not bid:
            return "YouTube: Трансляция не найдена"
        return await self.api_client.update_title(bid, title)

    async def set_game(self, game: str) -> str:
        if not self.token:
            return "YouTube: Нет токена"
        await self._ensure_token_valid()

        categories_map = {
            "gaming": "20", "games": "20", "игры": "20",
            "people": "22", "blogs": "22", "блоги": "22",
            "entertainment": "24", "развлечения": "24",
            "music": "10", "музыка": "10",
            "education": "27", "образование": "27",
            "tech": "28", "science": "28", "наука": "28", "технологии": "28"
        }

        normalized = game.lower().strip()
        category_id = "20"
        for k, v in categories_map.items():
            if k in normalized:
                category_id = v
                break

        if normalized.isdigit():
            category_id = normalized

        bid = await self.chat_client._resolve_broadcast_id()
        if not bid:
            return "YouTube: Трансляция не найдена"

        return await self.api_client.update_category(bid, category_id)

    async def create_stream(self, title: str, game: str = "20", description: str = "", stream_id: str = None,
                            latency: str = "ultraLow", is_shorts: bool = False) -> dict:
        if not self.token:
            return {"success": False, "error": "YouTube: Требуется авторизация"}
        await self._ensure_token_valid()
        return await self.api_client.create_broadcast(title, game, description, stream_id, latency, is_shorts)

    async def publish_stream(self) -> str:
        if not self.token:
            return "YouTube: Требуется авторизация"
        await self._ensure_token_valid()
        bid = await self.chat_client._resolve_broadcast_id()
        if not bid:
            return "YouTube: Трансляция не найдена"
        return await self.api_client.publish_broadcast(bid)

    async def stop_stream(self) -> str:
        if not self.token:
            return "YouTube: Требуется авторизация"
        await self._ensure_token_valid()
        bid = await self.chat_client._resolve_broadcast_id()
        if not bid:
            return "YouTube: Трансляция не найдена"
        return await self.api_client.stop_broadcast(bid)

    async def upload_thumbnail(self, image_path: str) -> str:
        if not self.token:
            return "YouTube: Требуется авторизация"
        await self._ensure_token_valid()
        bid = await self.chat_client._resolve_broadcast_id()
        if not bid:
            return "YouTube: Трансляция не найдена"
        return await self.api_client.upload_thumbnail_image(bid, image_path)

    async def _fetch_user_login(self) -> str:
        cached_name = self.token_data.get("broadcaster_name")
        if cached_name:
            return cached_name

        if not self.token:
            return "YouTube Owner"

        try:
            async with http_client.create_client(timeout=10.0) as client:
                resp = await client.get(
                    "https://youtube.googleapis.com/youtube/v3/channels",
                    params={"part": "snippet", "mine": "true"},
                    headers={"Authorization": f"Bearer {self.token}"}
                )
                if resp.status_code == 200:
                    data = resp.json()
                    if data.get("items"):
                        name = data["items"][0]["snippet"]["title"]
                        from app.auth.token_store import set_token
                        tdata = self.token_data
                        tdata["broadcaster_name"] = name
                        set_token("youtube", tdata)
                        return name
        except Exception as e:
            logger.error(f"YouTube Plugin: не удалось получить имя канала: {e}")
        return "YouTube Owner"

    async def start_chat_listener(self):
        await self.chat_client.start()

    async def stop_chat_listener(self):
        await self.chat_client.stop()

    async def send_chat_message(self, text: str, reply_parent_msg_id: str = None) -> bool:
        if not self.token:
            return False
        await self._ensure_token_valid()

        broadcast_id = await self.chat_client._resolve_broadcast_id()
        if not broadcast_id:
            logger.warning("YouTube Plugin: не удалось определить broadcast_id для отправки.")
            return False

        real_id = await self.api_client.send_chat_message(broadcast_id, text)
        if real_id:
            self._last_real_id = real_id
            self._sent_messages_cache.append(text)
            if len(self._sent_messages_cache) > 15:
                self._sent_messages_cache.pop(0)
            return True
        return False

    def register_sent_echo(self, echo_id: str):
        if self._last_real_id:
            from app.core.service_container import container
            bus = container.get("event_bus")
            if bus:
                bus.emit("chat.message_id_updated", {
                    "platform": "youtube",
                    "old_id": echo_id,
                    "new_id": self._last_real_id
                })
            self._last_real_id = None

    async def delete_chat_message(self, message_id: str) -> bool:
        if not self.token:
            return False
        await self._ensure_token_valid()

        if str(message_id).startswith("yt_") or str(message_id).startswith("ChwK") or len(message_id) < 30:
            cached_data = self._chat_history_cache.get(message_id)
            if not cached_data:
                logger.warning("YouTube Plugin: Сообщение отсутствует в локальной истории. Удаление невозможно.")
                return False

            logger.info(f"YouTube Plugin: Попытка сопоставить scraped ID {message_id} с реальным API ID...")
            real_id = await self.api_client.resolve_scraped_id(message_id, cached_data)
            if real_id:
                from app.core.service_container import container
                bus = container.get("event_bus")
                if bus:
                    bus.emit("chat.message_id_updated", {
                        "platform": "youtube",
                        "old_id": message_id,
                        "new_id": real_id
                    })
                message_id = real_id
            else:
                logger.warning("YouTube Plugin: Не удалось сопоставить ID. Удаление сообщения отменено.")
                return False

        res = await self.api_client.delete_message(message_id)
        if res:
            from app.core.service_container import container
            bus = container.get("event_bus")
            if bus:
                bus.emit("chat.message_deleted", {"platform": "youtube", "msg_id": message_id})
            return True
        return False

    async def pin_chat_message(self, message_id: str, duration: int = None) -> bool:
        logger.warning("YouTube: Платформа YouTube Live Chat API не поддерживает закрепление сообщений сторонними приложениями.")
        return False

    async def ban_chat_user(self, user_id: str, reason: str = "", duration: int = None) -> bool:
        if not self.token:
            return False
        await self._ensure_token_valid()
        return await self.api_client.ban_user(user_id, reason, duration)
