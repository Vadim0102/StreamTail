import json
import re
import asyncio
import time
from app.plugins.base import BasePlugin
from app.auth.token_store import get_token, is_token_valid, set_token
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


async def fetch_public_youtube_status(video_id: str) -> dict:
    """Read basic public live status from a watch page without consuming Data API quota."""
    url = f"https://www.youtube.com/watch?v={video_id}"
    async with http_client.create_client(timeout=15.0) as client:
        response = await client.get(
            url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/122.0.0.0 Safari/537.36"
                ),
                "Accept-Language": "en-US,en;q=0.9",
            },
            follow_redirects=True,
        )
    if response.status_code != 200:
        raise RuntimeError(f"YouTube public watch page returned HTTP {response.status_code}.")

    player_response = None
    for pattern in (
        r"ytInitialPlayerResponse\s*=\s*",
        r'"ytInitialPlayerResponse"\s*:\s*',
    ):
        match = re.search(pattern, response.text)
        if not match:
            continue
        try:
            player_response, _ = json.JSONDecoder().raw_decode(response.text[match.end():].lstrip())
            break
        except json.JSONDecodeError:
            continue

    if not isinstance(player_response, dict):
        raise RuntimeError("YouTube public watch page did not contain player metadata.")

    video = player_response.get("videoDetails") or {}
    microformat = (
        player_response.get("microformat", {})
        .get("playerMicroformatRenderer", {})
    )
    live_details = microformat.get("liveBroadcastDetails") or {}
    live_content = video.get("isLiveContent", False)
    is_live = bool(live_details.get("isLiveNow"))
    is_upcoming = bool(live_content and live_details.get("startTimestamp") and not live_details.get("endTimestamp"))
    title = video.get("title", "")
    if not video.get("videoId") or not title:
        raise RuntimeError("YouTube public watch page did not expose public video details.")

    return {
        "is_live": is_live,
        "viewers": 0,
        "title": title,
        "channel_title": str(video.get("author") or ""),
        "channel_id": str(video.get("channelId") or ""),
        "game": "",
        "likes": 0,
        "dislikes": 0,
        "custom_status": "🟢 В ЭФИРЕ" if is_live else ("🟡 НА ПОДГОТОВКЕ" if is_upcoming else "🔴 ОФФЛАЙН"),
        "needs_publish": False,
        "can_stop": False,
    }


class YouTubePlugin(BasePlugin):
    local_chat_echo_required = True

    def __init__(self, config=None):
        super().__init__(config)
        self.api_client = YouTubeApiClient(self)
        self.chat_client = YouTubeChatClient(self)

        self._last_real_id = None
        self._chat_history_cache = {}
        self._token_refresh_lock = asyncio.Lock()
        self._auto_broadcast_id = ""
        self._channel_display_name = ""
        self._broadcast_owner_id = ""
        self._status_cache: dict | None = None
        self._status_cache_at = 0.0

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
        return self.get_credential_secret() or self.token_data.get("access_token")

    @property
    def channel_slug(self) -> str:
        configured_channel = str(self.config.get("channel") or "").strip()
        if configured_channel:
            handle_match = re.search(r"youtube\.com/@([^/?]+)", configured_channel, re.IGNORECASE)
            if handle_match:
                return handle_match.group(1)
            if configured_channel.startswith("@"):
                return configured_channel[1:]
            if "://" in configured_channel:
                parts = [part for part in configured_channel.split("://", 1)[1].split("/") if part]
                if parts and parts[-1].lower() in {"live", "videos", "streams"} and len(parts) > 1:
                    return parts[-2].lstrip("@")
                if parts:
                    return parts[-1].lstrip("@")
            return configured_channel
        return str(
            getattr(self, "_channel_display_name", "")
            or self.token_data.get("broadcaster_name")
            or "YouTube"
        ).strip()

    @property
    def broadcast_id(self) -> str:
        # 1. Проверяем, есть ли уже готовый точный 11-символьный ID
        candidates = [
            self.config.get("broadcast_id"),
            getattr(self, "_auto_broadcast_id", ""),
        ]
        if self.instance_id == "youtube":
            candidates.insert(1, self.token_data.get("broadcast_id"))
        for candidate in candidates:
            if candidate:
                ext = extract_youtube_id(str(candidate))
                if len(ext) == 11 and "/" not in ext and not ext.startswith("@"):
                    return ext

        # 2. Иначе возвращаем сырое значение (хэндл или URL) для дальнейшего резолва
        raw = self.config.get("broadcast_id") or self.config.get("channel") or getattr(self, "_auto_broadcast_id", "")
        if self.instance_id == "youtube":
            raw = raw or self.token_data.get("broadcast_id", "")
        return extract_youtube_id(raw)

    def select_broadcast(self, broadcast_id: str) -> None:
        self.config["broadcast_id"] = broadcast_id
        if self.instance_id == "youtube":
            token_data = self.token_data
            token_data["broadcast_id"] = broadcast_id
            set_token("youtube", token_data)
        self._auto_broadcast_id = ""
        self._broadcast_owner_id = ""
        self._status_cache = None
        self.api_client.live_chat_id = None
        self.api_client.live_chat_broadcast_id = None
        self.api_client.ended_broadcast_id = None

    async def _ensure_token_valid(self) -> bool:
        if self.get_credential_secret():
            return True
        if is_token_valid("youtube"):
            return True

        async with self._token_refresh_lock:
            if is_token_valid("youtube"):
                return True

            tdata = self.token_data
            r_token = tdata.get("refresh_token")
            c_id = tdata.get("client_id") or self.get_credential_value("client_id") or self.config.get("client_id", "")
            c_sec = tdata.get("client_secret") or self.get_credential_value("client_secret") or self.config.get("client_secret", "")

            if r_token and c_id and c_sec:
                from app.auth import youtube_auth
                logger.info("YouTube: токен истек. Выполняем автоматический refresh...")
                refreshed = await youtube_auth.refresh(c_id, c_sec, r_token)
                if not refreshed:
                    logger.error("YouTube: automatic OAuth token refresh failed.")
                return refreshed
            logger.error(
                f"YouTube: access token is invalid and refresh cannot run "
                f"(refresh_token={bool(r_token)}, client_id={bool(c_id)}, client_secret={bool(c_sec)})."
            )
            return False

    async def _force_token_refresh(self, force: bool = True, rejected_token: str | None = None) -> bool:
        async with self._token_refresh_lock:
            if rejected_token and self.token != rejected_token:
                return True
            if not force and is_token_valid("youtube"):
                return True

            tdata = self.token_data
            r_token = tdata.get("refresh_token")
            c_id = tdata.get("client_id") or self.get_credential_value("client_id") or self.config.get("client_id", "")
            c_sec = tdata.get("client_secret") or self.get_credential_value("client_secret") or self.config.get("client_secret", "")

            if r_token and c_id and c_sec:
                from app.auth import youtube_auth
                logger.info("YouTube: initiating OAuth token refresh after API authentication failure.")
                refreshed = await youtube_auth.refresh(c_id, c_sec, r_token)
                if not refreshed:
                    logger.error("YouTube OAuth refresh failed after API rejected the access token.")
                return refreshed
            logger.error(
                f"YouTube OAuth refresh unavailable: refresh_token={bool(r_token)} "
                f"client_id={bool(c_id)} client_secret={bool(c_sec)}."
            )
            return False

    async def get_status(self):
        if self._status_cache is not None and time.monotonic() - self._status_cache_at < 60:
            logger.debug("YouTube status served from 60-second cache.")
            return dict(self._status_cache)

        if not self.token:
            raise RuntimeError("YouTube OAuth access token is missing; authorize YouTube in Settings.")
        if not await self._ensure_token_valid():
            raise RuntimeError("YouTube OAuth token is expired and could not be refreshed.")

        broadcast_id = self.broadcast_id
        logger.debug(
            f"YouTube status check starting: configured_or_cached_broadcast_id={broadcast_id or '<empty>'}."
        )

        if "/" in broadcast_id or broadcast_id.startswith("@") or len(broadcast_id) != 11:
            resolved = await resolve_youtube_live_from_url(broadcast_id)
            if resolved and len(resolved) == 11 and "/" not in resolved:
                broadcast_id = resolved
                self._auto_broadcast_id = resolved

        if not broadcast_id or len(broadcast_id) != 11:
            if self.instance_id != "youtube":
                raise RuntimeError("Укажите или привяжите трансляцию для этого подключения YouTube.")
            try:
                from app.auth.youtube_auth import _fetch_broadcast_id
                bid = await _fetch_broadcast_id(self.token)
                if bid and len(bid) == 11:
                    broadcast_id = bid
                    self._auto_broadcast_id = bid
                else:
                    raise RuntimeError("YouTube Data API could not resolve a broadcast ID for status check.")
            except Exception as e:
                logger.error(f"YouTube broadcast ID resolution failed: {e}")
                raise

        try:
            status = await self.api_client.fetch_status(broadcast_id)
            if status.get("lifecycle") in ("complete", "completed"):
                next_broadcast = await self.api_client.fetch_next_broadcast()
                next_id = (next_broadcast or {}).get("id")
                if next_id and next_id != broadcast_id:
                    logger.info(
                        f"YouTube: completed broadcast {broadcast_id}; "
                        f"automatically selecting {next_id}."
                    )
                    self.select_broadcast(next_id)
                    broadcast_id = next_id
                    status = await self.api_client.fetch_status(broadcast_id)
        except Exception as e:
            if "quota" in str(e).lower():
                logger.warning(
                    "YouTube Data API quota unavailable; trying public watch-page status "
                    f"for video ID={broadcast_id}."
                )
                try:
                    status = await fetch_public_youtube_status(broadcast_id)
                except Exception as public_error:
                    raise RuntimeError(
                        f"YouTube Data API quota is exhausted and public status fallback failed: {public_error}"
                    ) from e
                logger.info(
                    f"YouTube public watch-page status resolved video ID={broadcast_id}: "
                    f"is_live={status['is_live']}."
                )
                self._channel_display_name = status.get("channel_title") or self._channel_display_name
                self._broadcast_owner_id = status.get("channel_id", "")
                self._status_cache = dict(status)
                self._status_cache_at = time.monotonic()
                return status
            err_text = "Таймаут соединения" if "Timeout" in type(e).__name__ else f"{e!r}"
            logger.error(f"YouTube status check failed: {err_text}")
            raise

        if not status.get("title"):
            logger.warning(
                f"YouTube status check returned no title for broadcast/video ID={broadcast_id}; "
                "verify ID ownership and API response logs."
            )
        self._channel_display_name = status.get("channel_title") or self._channel_display_name
        self._broadcast_owner_id = status.get("channel_id", "")
        self._status_cache = dict(status)
        self._status_cache_at = time.monotonic()
        return status

    async def get_last_stream_settings(self) -> dict:
        if not self.token:
            raise RuntimeError("YouTube OAuth access token is missing.")
        if not await self._ensure_token_valid():
            raise RuntimeError("YouTube OAuth token is expired and could not be refreshed.")
        return await self.api_client.get_last_broadcast_details()

    async def edit_stream_details(self, broadcast_id: str, title: str = None, category_id: str = None, description: str = None, privacy: str = None) -> str:
        if not self.token:
            return "YouTube: Нет токена авторизации"
        await self._ensure_token_valid()
        return await self.api_client.edit_broadcast(broadcast_id, title=title, category_id=category_id, description=description, privacy=privacy)

    async def get_broadcasts(self, channel_name: str | None = None) -> list:
        if not self.token:
            raise RuntimeError("YouTube OAuth access token is missing.")
        if not await self._ensure_token_valid():
            raise RuntimeError("YouTube OAuth token is expired and could not be refreshed.")
        channel_name = str(channel_name or self.config.get("channel") or "").strip()
        if not channel_name:
            configured_broadcast = str(self.config.get("broadcast_id") or "").strip()
            is_video_reference = (
                bool(re.search(r"(?:watch\?v=|youtu\.be/|/live/|/embed/)", configured_broadcast))
                or bool(re.fullmatch(r"[a-zA-Z0-9_-]{11}", configured_broadcast))
            )
            if configured_broadcast and not is_video_reference:
                channel_name = configured_broadcast
        return await self.api_client.fetch_broadcasts(
            channel_name=channel_name,
        )

    async def get_live_streams(self) -> list:
        if not self.token:
            raise RuntimeError("YouTube OAuth access token is missing.")
        if not await self._ensure_token_valid():
            raise RuntimeError("YouTube OAuth token is expired and could not be refreshed.")
        return await self.api_client.fetch_live_streams()

    async def set_title(self, title: str) -> str:
        if not self.token:
            return "YouTube: Нет токена"
        await self._ensure_token_valid()
        bid = await self.chat_client._resolve_broadcast_id()
        if not bid:
            return "YouTube: Трансляция не найдена"
        return await self.api_client.update_title(bid, title)

    @staticmethod
    def _category_id_for(game: str) -> str:
        """Название категории/игры (или числовой ID) -> categoryId YouTube. По умолчанию 20 (Gaming)."""
        categories_map = {
            "gaming": "20", "games": "20", "игры": "20",
            "people": "22", "blogs": "22", "блоги": "22",
            "entertainment": "24", "развлечения": "24",
            "music": "10", "музыка": "10",
            "education": "27", "образование": "27",
            "tech": "28", "science": "28", "наука": "28", "технологии": "28"
        }

        normalized = str(game or "").lower().strip()
        if normalized.isdigit():
            return normalized
        for k, v in categories_map.items():
            if k in normalized:
                return v
        return "20"

    async def set_game(self, game: str) -> str:
        if not self.token:
            return "YouTube: Нет токена"
        await self._ensure_token_valid()

        category_id = self._category_id_for(game)

        bid = await self.chat_client._resolve_broadcast_id()
        if not bid:
            return "YouTube: Трансляция не найдена"

        return await self.api_client.update_category(bid, category_id)

    async def create_stream(self, title: str, game: str = "20", description: str = "", stream_id: str = None,
                            latency: str = "ultraLow", is_shorts: bool = False) -> dict:
        if not self.token:
            return {"success": False, "error": "YouTube: Требуется авторизация"}
        await self._ensure_token_valid()
        category_id = self._category_id_for(game) if str(game or "").strip() else ""
        return await self.api_client.create_broadcast(title, category_id, description, stream_id, latency, is_shorts)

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

    async def upload_thumbnail(self, image_path: str, broadcast_id: str | None = None) -> str:
        if not self.token:
            return "YouTube: Требуется авторизация"
        await self._ensure_token_valid()
        bid = broadcast_id or await self.chat_client._resolve_broadcast_id()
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
            async with http_client.create_client(proxy_url=self.proxy_url, timeout=10.0) as client:
                resp = await self.api_client._get(
                    client,
                    "channels.list(mine=true)",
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

        await self._fetch_user_login()
        real_id = await self.api_client.send_chat_message(broadcast_id, text)
        if real_id:
            self._last_real_id = real_id
            self.chat_client.register_sent_message(text)
            return True
        return False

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
                        "platform": self.instance_id,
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
                bus.emit("chat.message_deleted", {"platform": self.instance_id, "msg_id": message_id})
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
