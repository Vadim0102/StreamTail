import time
import asyncio
import httpx
from app.plugins.base import BasePlugin
from app.auth.token_store import get_token, is_token_valid
from app.utils.logger import logger
from app.utils import http_client


class GoodGamePlugin(BasePlugin):
    def __init__(self, config=None):
        super().__init__(config)
        self._last_real_id = None
        self._cached_user_login = None
        self._sent_messages_cache = []
        self._token_refresh_lock = asyncio.Lock()

        from app.platforms.goodgame.chat import GoodGameChatClient
        self.chat_client = GoodGameChatClient(self)

    def get_icon_image(self):
        from PIL import Image, ImageDraw

        img = Image.new("RGBA", (14, 14), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)

        draw.ellipse([1, 1, 12, 12], fill="#F68B1F")
        draw.arc([3, 3, 10, 10], 30, 320, fill="white", width=2)
        draw.rectangle([7, 6, 10, 8], fill="white")

        return img

    @property
    def token_data(self):
        return get_token("goodgame") or {}

    @property
    def token(self) -> str:
        return self.token_data.get("access_token", "")

    @property
    def channel_slug(self) -> str:
        raw = self.config.get("channel", "").strip()
        if not raw:
            raw = self._cached_user_login or self.token_data.get("broadcaster_login") or ""
        if not raw:
            return ""
        if "goodgame.ru/" in raw:
            parts = [p for p in raw.split("goodgame.ru/")[-1].strip("/").split("/") if p]
            if parts:
                if parts[0] in ("channel", "user", "streams") and len(parts) > 1:
                    raw = parts[1]
                else:
                    raw = parts[0]
        if raw.startswith("@"):
            raw = raw[1:]
        return raw.strip().lower()

    @property
    def headers(self):
        return {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
        }

    async def _auto_fetch_user_profile(self) -> str:
        if self._cached_user_login:
            return self._cached_user_login

        if self.token:
            try:
                async with http_client.create_client(timeout=10.0) as client:
                    resp = await client.get("https://goodgame.ru/api/4/user", headers=self.headers)
                    if resp.status_code == 200:
                        data = resp.json()
                        if isinstance(data, list) and len(data) > 0:
                            data = data[0]
                        if isinstance(data, dict):
                            username = data.get("username") or data.get("name")
                            if username:
                                self._cached_user_login = username
                                from app.auth.token_store import set_token
                                tdata = self.token_data
                                tdata["broadcaster_login"] = username
                                set_token("goodgame", tdata)
                                logger.info(f"GoodGame: Автоматически определено имя канала: '{username}'")
                                return username
            except Exception as e:
                logger.debug(f"GoodGame: Ошибка автоопределения профиля: {e!r}")

        return ""

    async def _ensure_token_valid(self) -> bool:
        if is_token_valid("goodgame"):
            return True

        async with self._token_refresh_lock:
            if is_token_valid("goodgame"):
                return True

            tdata = self.token_data
            r_token = tdata.get("refresh_token")
            c_id = tdata.get("client_id") or self.config.get("client_id", "")
            c_sec = tdata.get("client_secret") or self.config.get("client_secret", "")

            if r_token and c_id and c_sec:
                from app.auth import goodgame_auth
                logger.info("GoodGame: токен истек. Выполняем автоматический refresh...")
                return await goodgame_auth.refresh(c_id, c_sec, r_token)
            return False

    async def _get_stream_id(self, client: httpx.AsyncClient) -> str:
        if not self.channel_slug:
            await self._auto_fetch_user_profile()

        slug = self.channel_slug
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
        }
        if slug:
            try:
                url = f"https://goodgame.ru/api/4/users/{slug}/stream"
                resp = await client.get(url, headers=headers)
                if resp.status_code == 200:
                    data = resp.json()
                    if isinstance(data, list) and len(data) > 0:
                        data = data[0]
                    if isinstance(data, dict):
                        stream_id = data.get("id") or data.get("stream_id")
                        if stream_id:
                            return str(stream_id)
            except Exception as e:
                logger.debug(f"GoodGame: Не удалось получить ID по имени канала {slug}: {e!r}")

        if self.token:
            try:
                resp = await client.get("https://goodgame.ru/api/4/user", headers=self.headers)
                if resp.status_code == 200:
                    data = resp.json()
                    if isinstance(data, list) and len(data) > 0:
                        data = data[0]
                    if isinstance(data, dict):
                        stream_id = data.get("stream_id") or data.get("stream", {}).get("id") or data.get("channel", {}).get("id")
                        if stream_id:
                            return str(stream_id)
            except Exception as e:
                logger.debug(f"GoodGame: Не удалось получить ID из профиля: {e!r}")

        return ""

    async def _update_stream_info(self, client: httpx.AsyncClient, stream_id: str, title: str = None, game_id: int = None) -> str:
        get_url = "https://goodgame.ru/api/4/streams/for-helpers/game-title"
        get_params = {"id": stream_id}

        current_title = ""
        current_game_id = 0

        try:
            get_resp = await client.get(get_url, headers=self.headers, params=get_params)
            if get_resp.status_code == 200:
                data = get_resp.json()
                if isinstance(data, list) and len(data) > 0:
                    data = data[0]
                if isinstance(data, dict):
                    current_title = data.get("title") or ""
                    current_game_id = data.get("gameId") or 0
        except Exception as e:
            logger.debug(f"GoodGame: Не удалось прочитать текущие данные стрима перед записью: {e!r}")

        final_title = title if title is not None else current_title
        final_game_id = game_id if game_id is not None else current_game_id

        payload = {
            "id": int(stream_id),
            "title": final_title,
            "gameId": int(final_game_id)
        }

        try:
            resp = await client.post(get_url, headers=self.headers, params=get_params, json=payload)
            if resp.status_code == 200 and isinstance(resp.json(), dict) and resp.json().get("success") is True:
                return "GoodGame: Данные трансляции успешно обновлены"
            return f"GoodGame Ошибка ({resp.status_code}): {resp.text[:150]}"
        except Exception as e:
            return f"GoodGame Исключение при записи: {e!r}"

    def _parse_is_online(self, val) -> bool:
        if val is None:
            return False
        if isinstance(val, bool):
            return val
        if isinstance(val, (int, float)):
            return val != 0
        if isinstance(val, str):
            return val.strip().lower() in ("1", "true", "online", "yes", "live")
        return bool(val)

    # ── Чтение статуса ────────────────────────────────────────────────────────

    async def get_status(self):
        status = {"is_live": False, "viewers": 0, "title": "", "game": ""}

        if not self.channel_slug:
            await self._auto_fetch_user_profile()

        slug = self.channel_slug

        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
            "Accept": "application/json"
        }

        try:
            async with http_client.create_client() as client:
                if slug:
                    url = f"https://goodgame.ru/api/4/users/{slug}/stream"
                    resp = await client.get(url, headers=headers)
                    if resp.status_code == 200:
                        data = resp.json()
                        if isinstance(data, list) and len(data) > 0:
                            data = data[0]
                        if isinstance(data, dict):
                            is_online = self._parse_is_online(data.get("online") or data.get("is_online") or data.get("status"))
                            status.update({
                                "is_live": is_online,
                                "viewers": data.get("viewers", 0),
                                "title": data.get("title") or "",
                                "game": data.get("gameObj", {}).get("title", "") if isinstance(data.get("gameObj"), dict) else ""
                            })
                            if is_online:
                                return status

                stream_id = await self._get_stream_id(client)
                if stream_id:
                    url = f"https://goodgame.ru/api/4/streams/{stream_id}"
                    resp = await client.get(url, headers=headers)
                    if resp.status_code == 200:
                        data = resp.json()
                        stream = data if isinstance(data, dict) else (data[0] if isinstance(data, list) and data else {})
                        if isinstance(stream, dict):
                            is_online = self._parse_is_online(stream.get("online") or stream.get("is_online") or stream.get("status"))
                            status.update({
                                "is_live": is_online,
                                "viewers": stream.get("viewers", 0),
                                "title": stream.get("title") or "",
                                "game": stream.get("gameObj", {}).get("title", "") if isinstance(stream.get("gameObj"), dict) else ""
                            })
                            if is_online:
                                return status

                if slug:
                    url_legacy = f"https://goodgame.ru/api/getchannelstatus?id={slug}&fmt=json"
                    resp_leg = await client.get(url_legacy, headers=headers)
                    if resp_leg.status_code == 200:
                        data = resp_leg.json()
                        if isinstance(data, dict):
                            channel_data = data.get(slug) or (next(iter(data.values())) if data else {})
                            if isinstance(channel_data, dict):
                                st_val = channel_data.get("status") or channel_data.get("channel_status")
                                is_online = self._parse_is_online(st_val)
                                try:
                                    viewers_cnt = int(channel_data.get("viewers", 0))
                                except Exception:
                                    viewers_cnt = 0
                                status.update({
                                    "is_live": is_online,
                                    "viewers": viewers_cnt,
                                    "title": channel_data.get("title") or status["title"],
                                    "game": channel_data.get("game") or status["game"]
                                })

        except Exception as e:
            logger.error(f"GoodGame: ошибка получения статуса: {e!r}")
        return status

    # ── Запись ────────────────────────────────────────────────────────────────

    async def set_title(self, title: str) -> str:
        if not self.token:
            return "GoodGame: Нет токена авторизации"
        await self._ensure_token_valid()

        try:
            async with http_client.create_client() as client:
                stream_id = await self._get_stream_id(client)
                if not stream_id:
                    return "GoodGame: Не удалось определить ID трансляции"

                return await self._update_stream_info(client, stream_id, title=title)
        except Exception as e:
            return f"GoodGame Ошибка: {e!r}"

    async def set_game(self, game: str) -> str:
        if not self.token:
            return "GoodGame: Нет токена авторизации"
        await self._ensure_token_valid()

        try:
            async with http_client.create_client() as client:
                search_url = "https://goodgame.ru/api/4/games"
                search_resp = await client.get(search_url, params={"query": game}, headers=self.headers)
                game_id = None
                if search_resp.status_code == 200:
                    data = search_resp.json()
                    if isinstance(data, dict):
                        games_list = data.get("games", {}).get("list", {}).get("list", [])
                        if games_list and isinstance(games_list, list):
                            game_id = games_list[0].get("id")

                if not game_id:
                    return f"GoodGame: Игра '{game}' не найдена"

                stream_id = await self._get_stream_id(client)
                if not stream_id:
                    return "GoodGame: Не удалось определить ID трансляции"

                return await self._update_stream_info(client, stream_id, game_id=game_id)
        except Exception as e:
            return f"GoodGame Ошибка: {e!r}"

    async def refresh(self, client_id: str, client_secret: str, refresh_token: str) -> bool:
        from app.auth import goodgame_auth
        return await goodgame_auth.refresh(client_id, client_secret, refresh_token)

    async def _fetch_user_login(self) -> str:
        if self._cached_user_login:
            return self._cached_user_login

        await self._auto_fetch_user_profile()
        return self.channel_slug

    # ── Методы чата ──

    async def start_chat_listener(self):
        await self.chat_client.start()

    async def stop_chat_listener(self):
        await self.chat_client.stop()

    async def send_chat_message(self, text: str, reply_parent_msg_id: str = None) -> bool:
        return await self.chat_client.send_message(text, reply_parent_msg_id=reply_parent_msg_id)

    def register_sent_echo(self, echo_id: str):
        if self._last_real_id:
            from app.core.service_container import container
            bus = container.get("event_bus")
            if bus:
                bus.emit("chat.message_id_updated", {
                    "platform": "goodgame",
                    "old_id": echo_id,
                    "new_id": self._last_real_id
                })
            self._last_real_id = None
