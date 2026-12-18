import asyncio
import json
import ssl
import time
import inspect
import re
import httpx
import websockets

from app.core.schemas import ChatMessage, ChatAuthor
from app.utils import http_client
from app.utils.emotes import build_emote_img
from app.utils.reconnect import ReconnectBackoff
from app.utils.log_redact import redact_proxy_url
from app.utils.logger import logger
from collections import OrderedDict


class LiveVKChatClient:
    def __init__(self, plugin):
        self.plugin = plugin
        self._chat_task = None
        self._poll_task = None
        self._chat_running = False
        self._ws = None
        self._processed_msg_ids = OrderedDict()
        self._max_processed_ids = 1000
        self._smiles_db = {}
        self._last_unauthorized_warning = 0.0

    async def start(self):
        if self._chat_running:
            return
        self._chat_running = True
        self._chat_task = asyncio.create_task(self._websocket_loop())
        self._poll_task = asyncio.create_task(self._poll_chat_loop())
        asyncio.create_task(self._load_initial_history())
        logger.info("VK Live Chat: запущен гибридный сокет/HTTP-слушатель.")

    async def stop(self):
        self._chat_running = False
        if self._ws:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None

        if self._poll_task:
            self._poll_task.cancel()
            self._poll_task = None

        if self._chat_task:
            self._chat_task.cancel()
            self._chat_task = None

        logger.info("VK Live Chat: сокет-слушатель остановлен.")

    def _build_auth_headers(self) -> dict:
        return self.plugin.chat_headers

    async def _ensure_owner_id(self) -> str:
        if not self.plugin.owner_id:
            await self.plugin._auto_fetch_user_profile()
        return self.plugin.owner_id.lower()

    async def _preload_smile_sets(self, owner: str):
        """Предзагружает базу всех смайлов канала и глобальных наборов из VK Video Live v8 API."""
        if not owner:
            return
        url = f"https://api.live.vkvideo.ru/v8/channel/{owner}/smile_sets"
        try:
            async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=10.0) as client:
                headers = dict(self._build_auth_headers())
                resp = await client.get(url, headers=headers)
                if resp.status_code == 200:
                    data = resp.json()
                    smiles_map = data.get("data", {}).get("refs", {}).get("smiles", {})
                    if smiles_map and isinstance(smiles_map, dict):
                        self._smiles_db.update(smiles_map)
                        logger.info(f"VK Live Chat: Предзагружена база смайлов ({len(smiles_map)} шт.).")

                        urls_to_preload = []
                        for s_id, s_info in smiles_map.items():
                            if isinstance(s_info, dict):
                                img_info = s_info.get("image", {})
                                m_url = img_info.get("mediumUrl") or img_info.get("smallUrl")
                                if m_url:
                                    urls_to_preload.append(m_url)

                        if urls_to_preload:
                            asyncio.create_task(self._preload_emote_images(urls_to_preload[:40]))
        except Exception as e:
            logger.debug(f"VK Live Chat: ошибка предзагрузки smile_sets: {e!r}")

    async def _preload_emote_images(self, urls: list[str]):
        """Фоновая асинхронная загрузка картинок смайлов."""
        try:
            async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=10.0) as client:
                for url in urls:
                    try:
                        await client.get(url)
                    except Exception:
                        pass
        except Exception:
            pass

    async def send_message(self, text: str, reply_to_id: str | None = None) -> bool:
        owner = await self._ensure_owner_id()
        if not owner:
            logger.error("VK Live Chat: не задан owner_id, отправка сообщения невозможна.")
            return False

        payload_data = json.dumps([
            {"type": "text", "content": json.dumps([text, "unstyled", []], ensure_ascii=False), "modificator": ""},
            {"type": "text", "content": "", "modificator": "BLOCK_END"}
        ], ensure_ascii=False)
        form = {"data": payload_data}
        if reply_to_id:
            form["reply_to_id"] = str(reply_to_id)

        candidate_urls = [
            f"https://api.live.vkvideo.ru/v1/blog/{owner}/public_video_stream/chat",
            f"https://api.live.vkvideo.ru/v1/blog/{owner}/chat",
            f"https://api.live.vkvideo.ru/v1/channel/{owner}/stream/slot/default/chat",
            f"https://api.live.vkvideo.ru/v1/channel/{owner}/chat"
        ]

        try:
            async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=10.0) as client:
                headers = dict(self._build_auth_headers())
                headers["Content-Type"] = "application/x-www-form-urlencoded"

                for url in candidate_urls:
                    try:
                        resp = await client.post(url, headers=headers, data=form)
                        if resp.status_code in (200, 201):
                            logger.info(f"VK Live Chat: сообщение '{text}' успешно отправлено через {url}.")
                            return True
                        elif resp.status_code not in (404, 405):
                            logger.error(f"VK Live Chat: отправка сообщения ({url}) вернула статус {resp.status_code}: {resp.text[:300]!r}")
                            break
                    except Exception as ex_single:
                        logger.error(f"VK Live Chat: исключение при запросе к {url}: {ex_single!r}")
                return False
        except Exception as e:
            logger.error(f"VK Live Chat: ошибка отправки сообщения: {e!r}")
            return False

    async def delete_message(self, message_id: str) -> bool:
        owner = await self._ensure_owner_id()
        if not owner:
            logger.error("VK Live Chat: не задан owner_id, удаление сообщения невозможно.")
            return False

        url = f"https://api.live.vkvideo.ru/v1/blog/{owner}/public_video_stream/chat/{message_id}"
        try:
            async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=10.0) as client:
                resp = await client.delete(url, headers=self._build_auth_headers())
                if resp.status_code == 200:
                    logger.debug(f"VK Live Chat: сообщение {message_id} удалено.")
                    return True
                logger.error(f"VK Live Chat: удаление сообщения {message_id} вернуло статус {resp.status_code}: {resp.text[:300]!r}")
                return False
        except Exception as e:
            logger.error(f"VK Live Chat: ошибка удаления сообщения {message_id}: {e!r}")
            return False

    async def pin_message(self, message_id: str, kind: str = "permanent", reactable: bool = True) -> bool:
        owner = await self._ensure_owner_id()
        if not owner:
            logger.error("VK Live Chat: не задан owner_id, закрепление невозможно.")
            return False

        form = {"kind": kind, "message_id": str(message_id), "reactable": "true" if reactable else "false"}
        url = f"https://api.live.vkvideo.ru/v1/channel/{owner}/stream/slot/default/chat/pinned_message"
        try:
            async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=10.0) as client:
                headers = dict(self._build_auth_headers())
                headers["Content-Type"] = "application/x-www-form-urlencoded"
                resp = await client.post(url, headers=headers, data=form)
                if resp.status_code == 200:
                    logger.debug(f"VK Live Chat: сообщение {message_id} закреплено.")
                    return True
                logger.error(f"VK Live Chat: закрепление сообщения {message_id} вернуло статус {resp.status_code}: {resp.text[:300]!r}")
                return False
        except Exception as e:
            logger.error(f"VK Live Chat: ошибка закрепления сообщения {message_id}: {e!r}")
            return False

    async def unpin_message(self) -> bool:
        owner = await self._ensure_owner_id()
        if not owner:
            logger.error("VK Live Chat: не задан owner_id, открепление невозможно.")
            return False

        url = f"https://api.live.vkvideo.ru/v1/channel/{owner}/stream/slot/default/chat/pinned_message"
        try:
            async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=10.0) as client:
                resp = await client.delete(url, headers=self._build_auth_headers())
                if resp.status_code == 200:
                    logger.debug("VK Live Chat: закреплённое сообщение снято.")
                    return True
                logger.error(f"VK Live Chat: открепление вернуло статус {resp.status_code}: {resp.text[:300]!r}")
                return False
        except Exception as e:
            logger.error(f"VK Live Chat: ошибка открепления: {e!r}")
            return False

    async def mute_user(self, user_id: str, duration_seconds: int | None = 600, reason: str = "") -> bool:
        owner = await self._ensure_owner_id()
        if not owner:
            logger.error("VK Live Chat: не задан owner_id, мьют невозможен.")
            return False

        url = f"https://api.live.vkvideo.ru/v1/channel/{owner}/public_video_stream/ban/stream/slot/default"
        form = {
            "user_id": str(user_id),
            "period": str(duration_seconds or 600),
            "by_stream": "false",
            "is_permanent": "false"
        }

        try:
            async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=10.0) as client:
                headers = dict(self._build_auth_headers())
                headers["Content-Type"] = "application/x-www-form-urlencoded"
                resp = await client.put(url, headers=headers, data=form)
                if resp.status_code == 200:
                    logger.info(f"VK Live Chat: пользователю {user_id} выдан таймаут на {duration_seconds}с.")
                    return True
                logger.error(f"VK Live Chat: мьют пользователя {user_id} вернул статус {resp.status_code}: {resp.text[:300]!r}")
                return False
        except Exception as e:
            logger.error(f"VK Live Chat: ошибка mute_user: {e!r}")
            return False

    async def ban_user(self, user_id: str, reason: str = "") -> bool:
        owner = await self._ensure_owner_id()
        if not owner:
            logger.error("VK Live Chat: не задан owner_id, бан невозможен.")
            return False

        url = f"https://api.live.vkvideo.ru/v1/channel/{owner}/public_video_stream/ban/stream/slot/default"
        form = {
            "user_id": str(user_id),
            "is_permanent": "true",
            "by_stream": "false",
            "clean_messages": "true"
        }

        try:
            async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=10.0) as client:
                headers = dict(self._build_auth_headers())
                headers["Content-Type"] = "application/x-www-form-urlencoded"
                resp = await client.put(url, headers=headers, data=form)
                if resp.status_code == 200:
                    logger.info(f"VK Live Chat: пользователь {user_id} забанен перманентно.")
                    return True
                logger.error(f"VK Live Chat: бан пользователя {user_id} вернул статус {resp.status_code}: {resp.text[:300]!r}")
                return False
        except Exception as e:
            logger.error(f"VK Live Chat: ошибка ban_user: {e!r}")
            return False

    async def unban_user(self, user_id: str) -> bool:
        owner = await self._ensure_owner_id()
        if not owner:
            return False

        url = f"https://api.live.vkvideo.ru/v1/channel/{owner}/public_video_stream/ban/stream/slot/default"
        params = {
            "by_stream": "false",
            "user_id": str(user_id)
        }

        try:
            async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=10.0) as client:
                resp = await client.delete(url, headers=self._build_auth_headers(), params=params)
                if resp.status_code == 200:
                    logger.info(f"VK Live Chat: пользователь {user_id} разбанен.")
                    return True
                return False
        except Exception as e:
            logger.error(f"VK Live Chat: ошибка unban_user: {e!r}")
            return False

    async def _load_initial_history(self):
        await asyncio.sleep(1)
        owner = await self._ensure_owner_id()
        if not owner:
            return

        asyncio.create_task(self._preload_smile_sets(owner))

        logger.info("VK Live Chat: загрузка начальной истории чата...")
        history_items = []

        try:
            async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=10.0) as client:
                headers = dict(self._build_auth_headers())

                endpoints = [
                    f"https://api.live.vkvideo.ru/v1/blog/{owner}/public_video_stream/chat/messages",
                    f"https://api.live.vkvideo.ru/v1/channel/{owner}/stream/slot/default/chat",
                    f"https://api.live.vkvideo.ru/v1/channel/{owner}/chat/messages"
                ]

                for url in endpoints:
                    try:
                        resp = await client.get(url, headers=headers, params={"limit": 50})
                        if resp.status_code == 200:
                            res_json = resp.json()
                            items = res_json.get("data") or res_json.get("items") or res_json.get("messages")
                            if isinstance(items, list) and items:
                                history_items = items
                                try:
                                    from app.utils import raw_log
                                    raw_log.write_raw("livevk", {"history": items}, event="history_fetch", redact=True)
                                except Exception:
                                    pass
                                logger.debug(f"VK Live Chat: Успешно загружена история ({len(items)} сообщ.) через {url}")
                                break
                    except Exception as e:
                        logger.debug(f"VK Live Chat: Ошибка запроса истории через {url}: {e!r}")

        except Exception as e:
            logger.debug(f"VK Live Chat: Ошибка загрузки истории: {e!r}")

        if history_items:
            from app.core.service_container import container
            bus = container.get("event_bus")
            if bus:
                for item in reversed(history_items):
                    try:
                        from app.utils import raw_log
                        raw_log.write_raw("livevk", item, event="history_item", redact=True)
                    except Exception:
                        pass
                    msg = self._parse_chat_message(item, is_history=True)
                    if msg:
                        self._emit_chat_message(msg)

        from app.core.service_container import container
        bus = container.get("event_bus")
        if bus:
            bus.emit("chat.history_loaded", {"platform": self.plugin.instance_id})

    async def _poll_chat_loop(self):
        await asyncio.sleep(3)
        while self._chat_running:
            try:
                owner = await self._ensure_owner_id()
                if owner:
                    await self._fetch_recent_chat_messages(owner)
                await asyncio.sleep(5)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.debug(f"VK Live Chat: ошибка резервного опроса: {e!r}")
                await asyncio.sleep(6)

    async def _fetch_recent_chat_messages(self, owner: str):
        endpoints = [
            f"https://api.live.vkvideo.ru/v1/blog/{owner}/public_video_stream/chat/messages",
            f"https://api.live.vkvideo.ru/v1/channel/{owner}/stream/slot/default/chat",
            f"https://api.live.vkvideo.ru/v1/channel/{owner}/chat/messages"
        ]

        try:
            async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=8.0) as client:
                headers = dict(self._build_auth_headers())
                for url in endpoints:
                    try:
                        resp = await client.get(url, headers=headers, params={"limit": 20})
                        if resp.status_code == 200:
                            res_json = resp.json()
                            items = res_json.get("data") or res_json.get("items") or res_json.get("messages")
                            if isinstance(items, list) and items:
                                from app.core.service_container import container
                                bus = container.get("event_bus")
                                if bus:
                                    for item in reversed(items):
                                        try:
                                            from app.utils import raw_log
                                            raw_log.write_raw("livevk", item, event="recent_item", redact=True)
                                        except Exception:
                                            pass
                                        msg = self._parse_chat_message(item, is_history=False)
                                        if msg:
                                            self._emit_chat_message(msg)
                                break
                        elif resp.status_code == 401:
                            self._warn_unauthorized_credentials()
                    except Exception:
                        pass
        except Exception:
            pass

    async def _fetch_global_ws_token(self, client: httpx.AsyncClient) -> str:
        try:
            resp = await client.get("https://api.live.vkvideo.ru/v1/app/config")
            if resp.status_code == 200:
                data = resp.json()
                ws_obj = data.get("websocket") or data.get("data", {}).get("websocket") or {}
                if isinstance(ws_obj, dict):
                    tok = ws_obj.get("token") or ws_obj.get("wsToken")
                    if tok and str(tok).startswith("ey") and len(str(tok)) > 50:
                        logger.debug("VK Live Chat: Получен глобальный ws_token из /v1/app/config.")
                        return str(tok).strip()
        except Exception as e:
            logger.debug(f"VK Live Chat: Ошибка при запросе /app/config: {e!r}")

        try:
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
            }
            resp = await client.get("https://live.vkvideo.ru/", headers=headers)
            if resp.status_code == 200:
                html = resp.text
                match = re.search(r'"websocket"\s*:\s*\{[^}]*"token"\s*:\s*"(ey[A-Za-z0-9_\-\.]{50,})"', html)
                if not match:
                    match = re.search(r'"token"\s*:\s*"(ey[A-Za-z0-9_\-\.]{50,})"', html)

                if match:
                    tok = match.group(1)
                    logger.debug("VK Live Chat: Успешно спарсен глобальный ws_token из HTML live.vkvideo.ru.")
                    return tok
        except Exception as e:
            logger.debug(f"VK Live Chat: Ошибка при парсинге HTML страницы: {e!r}")

        return ""

    @staticmethod
    def _walk_response_objects(payload, max_depth=8):
        pending = [(payload, 0)]
        while pending:
            value, depth = pending.pop()
            if depth > max_depth:
                continue
            if isinstance(value, dict):
                yield value
                pending.extend((child, depth + 1) for child in value.values())
            elif isinstance(value, list):
                pending.extend((child, depth + 1) for child in value)

    @classmethod
    def _extract_chat_channels(cls, payload) -> list[str]:
        channel_keys = {
            "wschatchannel",
            "ws_chat_channel",
            "centrifugochannel",
            "centrifugo_channel",
            "chatchannel",
            "chat_channel",
            "channelid",
            "channel_id",
            "channel",
            "topic",
        }
        channels = []
        for item in cls._walk_response_objects(payload):
            for key, value in item.items():
                if str(key).replace("-", "_").lower() not in channel_keys:
                    continue
                if isinstance(value, (str, int)) and not isinstance(value, bool):
                    candidate = str(value).strip()
                    if candidate and candidate not in channels:
                        channels.append(candidate)
        return channels

    @classmethod
    def _extract_owner_ids(cls, payload) -> list[str]:
        owner_ids = []
        for item in cls._walk_response_objects(payload):
            owner = item.get("owner")
            if isinstance(owner, dict):
                owner_id = owner.get("id") or owner.get("ownerId") or owner.get("owner_id")
                if owner_id:
                    candidate = str(owner_id).strip()
                    if candidate and candidate not in owner_ids:
                        owner_ids.append(candidate)
            for key in ("ownerId", "owner_id"):
                owner_id = item.get(key)
                if owner_id:
                    candidate = str(owner_id).strip()
                    if candidate and candidate not in owner_ids:
                        owner_ids.append(candidate)
        return owner_ids

    @staticmethod
    def _extract_response_ids(payload) -> list[str]:
        response_ids = []
        pending = [payload]
        while pending:
            item = pending.pop(0)
            if not isinstance(item, dict):
                continue
            direct_id = item.get("id")
            if direct_id:
                candidate = str(direct_id).strip()
                if candidate and candidate not in response_ids:
                    response_ids.append(candidate)
            for key in ("data", "result", "public_video_stream"):
                child = item.get(key)
                if isinstance(child, dict):
                    pending.append(child)
        return response_ids

    @classmethod
    def _response_shape(cls, payload) -> list[str]:
        keys = set()
        for item in cls._walk_response_objects(payload, max_depth=4):
            keys.update(str(key) for key in item)
            if len(keys) >= 40:
                break
        return sorted(keys)[:40]

    async def _fetch_channel_chat_info(self) -> tuple[list[str], str]:
        chat_channels = []
        ws_token = ""
        unauthorized = False

        owner = await self._ensure_owner_id()
        if not owner:
            return [], ""

        try:
            async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=10.0) as client:
                headers = dict(self._build_auth_headers())

                ws_token = await self._fetch_global_ws_token(client)

                url_chat_user = f"https://api.live.vkvideo.ru/v1/blog/{owner}/public_video_stream/chat/user/"
                try:
                    resp_cu = await client.get(url_chat_user, headers=headers)
                    if resp_cu.status_code == 200:
                        data_cu = resp_cu.json()
                        logger.debug(
                            "VK Live Chat: chat/user/ вернул HTTP 200; поля ответа={}.",
                            self._response_shape(data_cu),
                        )
                        for channel in self._extract_chat_channels(data_cu):
                            if channel not in chat_channels:
                                chat_channels.append(channel)

                        for owner_id in self._extract_owner_ids(data_cu):
                            channel = f"channel-chat:{owner_id}"
                            if channel not in chat_channels:
                                chat_channels.append(channel)
                    else:
                        unauthorized |= resp_cu.status_code == 401
                        logger.debug(
                            "VK Live Chat: chat/user/ вернул HTTP {}.",
                            resp_cu.status_code,
                        )
                except Exception as e:
                    logger.debug(f"VK Live Chat: Ошибка при запросе chat/user/: {e!r}")

                urls_fallback = [
                    f"https://api.live.vkvideo.ru/v1/blog/{owner}/public_video_stream",
                    f"https://api.live.vkvideo.ru/v1/blog/{owner}",
                    f"https://api.live.vkvideo.ru/v1/channel/{owner}"
                ]
                for url_f in urls_fallback:
                    try:
                        resp_f = await client.get(url_f, headers=headers)
                        if resp_f.status_code == 200:
                            data_f = resp_f.json()
                            logger.debug(
                                "VK Live Chat: {} вернул HTTP 200; поля ответа={}.",
                                url_f.removeprefix("https://api.live.vkvideo.ru/v1"),
                                self._response_shape(data_f),
                            )
                            for channel in self._extract_chat_channels(data_f):
                                if channel not in chat_channels:
                                    chat_channels.append(channel)

                            owner_ids = self._extract_owner_ids(data_f)
                            owner_ids.extend(self._extract_response_ids(data_f))
                            for owner_id in owner_ids:
                                channel = f"channel-chat:{owner_id}"
                                if owner_id and channel not in chat_channels:
                                    chat_channels.append(channel)
                        else:
                            unauthorized |= resp_f.status_code == 401
                            logger.debug(
                                "VK Live Chat: {} вернул HTTP {}.",
                                url_f.removeprefix("https://api.live.vkvideo.ru/v1"),
                                resp_f.status_code,
                            )
                    except Exception as e:
                        logger.debug(
                            "VK Live Chat: ошибка запроса {}: {!r}",
                            url_f.removeprefix("https://api.live.vkvideo.ru/v1"),
                            e,
                        )

        except Exception as ex:
            logger.debug(f"VK Live Chat: исключение в _fetch_channel_chat_info: {ex!r}")

        now = time.monotonic()
        if unauthorized and not chat_channels and (
            not self._last_unauthorized_warning or now - self._last_unauthorized_warning >= 300
        ):
            self._warn_unauthorized_credentials()

        logger.debug(f"VK Live Chat: топики={chat_channels}, ws_token={'получен' if ws_token else 'не получен'}.")
        return chat_channels, ws_token

    def _warn_unauthorized_credentials(self) -> None:
        now = time.monotonic()
        if self._last_unauthorized_warning and now - self._last_unauthorized_warning < 300:
            return
        logger.warning(
            "VK Live Chat: API вернул HTTP 401. Cookies/API-токен устарел или не имеет доступа; "
            "обновите credentials в настройках."
        )
        self._last_unauthorized_warning = now

    async def _websocket_loop(self):
        backoff = ReconnectBackoff(initial=5, max_backoff=120, label="VK Live Chat")

        while self._chat_running:
            try:
                owner = await self._ensure_owner_id()
                if not owner:
                    await asyncio.sleep(5)
                    continue

                chat_channels, ws_token = await self._fetch_channel_chat_info()
                if not chat_channels:
                    logger.warning("VK Live Chat: не удалось определить Centrifugo-канал. Реконнект через 10с...")
                    await asyncio.sleep(10)
                    continue

                if not ws_token:
                    logger.warning("VK Live Chat: не удалось получить глобальный WebSocket JWT токен. Реконнект через 10с...")
                    await asyncio.sleep(10)
                    continue

                ssl_context = ssl.create_default_context()
                url = "wss://pubsub.live.vkvideo.ru/connection/websocket?cf_protocol_version=v2"

                ws_headers = {
                    "Origin": "https://live.vkvideo.ru",
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
                }

                sig = inspect.signature(websockets.connect)
                connect_kwargs = {}
                if "additional_headers" in sig.parameters:
                    connect_kwargs["additional_headers"] = ws_headers
                else:
                    connect_kwargs["extra_headers"] = ws_headers

                proxy = http_client.get_proxy_settings(self.plugin.instance_id)
                if proxy:
                    logger.debug(f"VK Live Chat: сокет туннелируется через прокси {redact_proxy_url(proxy)}")
                    sock = await asyncio.get_running_loop().run_in_executor(
                        None, http_client.connect_via_proxy_sync, "pubsub.live.vkvideo.ru", 443, proxy
                    )
                    ws = await http_client.ws_connect_owned_sock(
                        sock,
                        url,
                        ssl=ssl_context,
                        server_hostname="pubsub.live.vkvideo.ru",
                        ping_interval=None,
                        ping_timeout=None,
                        **connect_kwargs
                    )
                else:
                    ws = await websockets.connect(
                        url,
                        ssl=ssl_context,
                        ping_interval=None,
                        ping_timeout=None,
                        **connect_kwargs
                    )

                self._ws = ws
                backoff.reset()

                connect_body = {
                    "token": ws_token,
                    "name": "js",
                    "version": "3.6.2"
                }

                await ws.send(json.dumps({"id": 1, "connect": connect_body}))
                logger.debug("VK Live Chat: Отправлен connect-фрейм с глобальным JWT.")

                raw_connect_resp = await ws.recv()
                while raw_connect_resp in ("{}", "[]"):
                    # "{}" от сервера в любой момент — это server-side PING по протоколу
                    # Centrifugo, а не пустой технический фрейм. Раньше он тут просто
                    # отбрасывался без ответного PONG ("{}"), из-за чего сервер, не
                    # дождавшись PONG, закрывал сокет кодом 3012 "no pong" уже через
                    # несколько секунд после успешного connect/subscribe.
                    if raw_connect_resp == "{}":
                        try:
                            await ws.send("{}")
                        except Exception:
                            pass
                    raw_connect_resp = await ws.recv()

                resp_data = json.loads(raw_connect_resp)
                connect_resp = resp_data[0] if isinstance(resp_data, list) and resp_data else resp_data
                logger.debug(f"VK Live Chat: Ответ сервера на connect: {connect_resp}")

                if isinstance(connect_resp, dict) and "error" in connect_resp:
                    logger.error(f"VK Live Chat: Ошибка авторизации Centrifugo: {connect_resp['error']}")
                    await ws.close()
                    await asyncio.sleep(5)
                    continue

                for idx, channel_name in enumerate(chat_channels, start=2):
                    await ws.send(json.dumps({"id": idx, "subscribe": {"channel": channel_name}}))
                    raw_sub_resp = await ws.recv()
                    while raw_sub_resp in ("{}", "[]"):
                        # См. комментарий выше про PING во время connect — та же проблема
                        # может возникнуть и во время фазы подписки на каналы.
                        if raw_sub_resp == "{}":
                            try:
                                await ws.send("{}")
                            except Exception:
                                pass
                        raw_sub_resp = await ws.recv()

                    sub_data = json.loads(raw_sub_resp)
                    sub_resp = sub_data[0] if isinstance(sub_data, list) and sub_data else sub_data
                    logger.debug(f"VK Live Chat: Ответ сервера на подписку {channel_name}: {sub_resp}")

                logger.info(f"VK Live Chat: Успешная подписка на Centrifugo-каналы {chat_channels}!")

                async for raw_message in ws:
                    if not self._chat_running:
                        break

                    # Ответ PONG ({}) на PING ({}) от сервера Centrifugo
                    if raw_message == "{}":
                        try:
                            await ws.send("{}")
                        except Exception:
                            pass
                        continue
                    elif raw_message == "[]":
                        continue

                    logger.debug(f"VK Live Chat: получен сырой фрейм: {raw_message[:500]!r}")

                    data = json.loads(raw_message)
                    if isinstance(data, list):
                        for item in data:
                            await self._handle_websocket_message(item)
                    elif isinstance(data, dict):
                        await self._handle_websocket_message(data)


            except asyncio.CancelledError:
                break

            except Exception as e:
                logger.error(f"VK Live Chat: сбой веб-сокета: {e!r}. Реконнект через {backoff.current}с...")
                await backoff.wait()

            finally:
                if self._ws is not None:
                    try:
                        await self._ws.close()
                    except Exception:
                        pass
                self._ws = None

        if self._ws:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None

    async def _handle_websocket_message(self, data: dict):
        if not isinstance(data, dict):
            return

        push_data = data.get("push")
        if not push_data or not isinstance(push_data, dict):
            return

        pub_obj = push_data.get("pub")
        if not pub_obj or not isinstance(pub_obj, dict):
            return

        pub_data = pub_obj.get("data")
        if not pub_data:
            return

        msg = self._parse_chat_message(pub_data, is_history=False)
        if msg:
            logger.info(f"VK Live Chat: Новое live-сообщение от {msg.author.name}: '{msg.text}'")
            self._emit_chat_message(msg)

    def _emit_chat_message(self, msg: ChatMessage) -> None:
        from app.core.service_container import container
        bus = container.get("event_bus")
        if not bus:
            return
        payload = msg.to_dict()
        if msg.is_event:
            payload["hide_from_overlay"] = True
        bus.emit("chat.message_received", payload)

    @staticmethod
    def _event_type(pub_data: dict) -> str:
        event_keys = ("event_type", "eventType", "event", "type", "kind", "action")
        event_terms = ("donat", "paid", "subscription", "subscribe", "subscriber", "gift", "follow", "raid", "event", "tip", "cheer")
        pending = [pub_data]
        while pending:
            current = pending.pop()
            if isinstance(current, dict):
                for key in event_keys:
                    value = current.get(key)
                    if isinstance(value, str):
                        normalized = value.strip().casefold().replace("-", "_")
                        if normalized in ("sub", "new_sub") or any(term in normalized for term in event_terms):
                            return normalized
                pending.extend(value for value in current.values() if isinstance(value, (dict, list)))
            elif isinstance(current, list):
                pending.extend(value for value in current if isinstance(value, (dict, list)))
        return ""

    @staticmethod
    def _event_label(event_type: str) -> str:
        if any(term in event_type for term in ("donat", "paid", "tip", "cheer")):
            return "Донат"
        if any(term in event_type for term in ("subscription", "subscribe", "subscriber", "sub")):
            return "Подписка"
        if "gift" in event_type:
            return "Подарок"
        if "follow" in event_type:
            return "Новый подписчик"
        if "raid" in event_type:
            return "Рейд"
        return "Событие"

    def _parse_chat_message(self, pub_data, is_history: bool = False) -> ChatMessage | None:
        try:
            if isinstance(pub_data, str):
                try:
                    pub_data = json.loads(pub_data)
                except Exception:
                    return None

            if not isinstance(pub_data, dict):
                return None

            event_type = self._event_type(pub_data)
            if "data" in pub_data and isinstance(pub_data["data"], dict) and ("author" in pub_data["data"] or "id" in pub_data["data"]):
                pub_data = pub_data["data"]

            event_type = self._event_type(pub_data) or event_type
            author_data = pub_data.get("author") or pub_data.get("user") or pub_data.get("from") or {}
            if isinstance(author_data, dict):
                author_id = str(author_data.get("id", ""))
                author_name = author_data.get("displayName") or author_data.get("name") or author_data.get("nick") or "User"
                avatar_url = author_data.get("avatarUrl") or author_data.get("avatar")
                is_owner = author_data.get("isOwner", False)
                is_mod = author_data.get("isChannelModerator", False) or author_data.get("isChatModerator", False) or is_owner
                raw_badges = author_data.get("badges", [])
            else:
                author_id = ""
                author_name = str(author_data) if author_data else "User"
                avatar_url = None
                is_owner = False
                is_mod = False
                raw_badges = []

            text_blocks = []

            def append_content(value, fallback_name=""):
                if isinstance(value, str):
                    content = value.strip()
                    if content.startswith(("[", "{")):
                        try:
                            decoded = json.loads(content)
                        except (TypeError, ValueError):
                            decoded = None
                        if decoded is not None:
                            append_content(decoded, fallback_name)
                            return
                    if content:
                        text_blocks.append(content)
                    return

                if isinstance(value, list):
                    if value and isinstance(value[0], str):
                        append_content(value[0], fallback_name)
                    else:
                        for item in value:
                            append_content(item, fallback_name)
                    return

                if not isinstance(value, dict):
                    return

                image = value.get("image") or value.get("smile") or value.get("emote")
                if isinstance(image, dict):
                    value = {**image, **value}
                image_url = (
                    value.get("mediumUrl") or value.get("smallUrl")
                    or value.get("largeUrl") or value.get("url")
                )
                if image_url:
                    name = value.get("name") or value.get("fullName") or fallback_name or "smile"
                    text_blocks.append(build_emote_img(str(image_url), str(name)))
                    return

                nested_content = value.get("content")
                if nested_content is not None and nested_content is not value:
                    append_content(nested_content, value.get("name") or fallback_name)
                    return

                text_value = value.get("text") or value.get("value")
                if isinstance(text_value, (str, list, dict)):
                    append_content(text_value, fallback_name)

            for direct_field in ("text", "content", "message", "body"):
                val = pub_data.get(direct_field)
                if isinstance(val, str) and val.strip():
                    append_content(val)
                    break

            if not text_blocks:
                data_blocks = pub_data.get("data", [])
                if isinstance(data_blocks, list):
                    for block in data_blocks:
                        if isinstance(block, dict):
                            block_type = block.get("type", "")

                            # 1. Разбор блоков упоминания (mention)
                            if block_type == "mention":
                                m_name = block.get("displayName") or block.get("name") or block.get("nick") or ""
                                if m_name:
                                    formatted_mention = m_name if m_name.startswith("@") else f"@{m_name}"
                                    text_blocks.append(formatted_mention)
                                    continue

                            # 2. Разбор блоков эмодзи / смайлов (smile, emoji, emote)
                            elif block_type in ("smile", "emoji", "emote", "image"):
                                s_id = str(block.get("id") or "")
                                s_name = block.get("name") or ""
                                s_url = block.get("mediumUrl") or block.get("smallUrl") or block.get("largeUrl") or ""
                                image_data = block.get("image")
                                if not s_url and isinstance(image_data, dict):
                                    s_url = image_data.get("mediumUrl") or image_data.get("smallUrl") or image_data.get("largeUrl") or ""

                                # Если URL не пришел в сообщении, ищем его в предзагруженной базе канала
                                if not s_url and s_id and s_id in self._smiles_db:
                                    ref_info = self._smiles_db[s_id]
                                    if isinstance(ref_info, dict):
                                        s_name = s_name or ref_info.get("fullName") or ref_info.get("baseName") or "smile"
                                        img_obj = ref_info.get("image", {})
                                        if isinstance(img_obj, dict):
                                            s_url = img_obj.get("mediumUrl") or img_obj.get("smallUrl") or img_obj.get("largeUrl") or ""

                                if s_url:
                                    s_name = s_name or "smile"
                                    text_blocks.append(build_emote_img(s_url, s_name))
                                else:
                                    before_parse = len(text_blocks)
                                    append_content(block, s_name or "smile")
                                    if len(text_blocks) == before_parse:
                                        text_blocks.append(f":{s_name or 'smile'}:")
                                continue

                            # 3. Разбор блоков ссылок (link)
                            elif block_type == "link":
                                link_url = block.get("url") or block.get("content") or ""
                                if link_url:
                                    text_blocks.append(str(link_url).strip())
                                    continue

                            # 4. Разбор стандартного текста (text) и остальных элементов
                            content_raw = block.get("content") or block.get("text") or block.get("val") or ""
                            if content_raw:
                                append_content(content_raw, block.get("name", ""))

                        elif isinstance(block, str) and block.strip():
                            text_blocks.append(block.strip())

                elif isinstance(data_blocks, str) and data_blocks.strip():
                    text_blocks.append(data_blocks.strip())

            text = "".join(text_blocks).strip()
            if event_type:
                label = self._event_label(event_type)
                amount = pub_data.get("amount") or pub_data.get("amountText") or pub_data.get("value")
                if amount:
                    label += f" ({amount})"
                if text:
                    text = f"{label}: {text}"
                else:
                    detail = pub_data.get("title") or pub_data.get("name")
                    text = f"{label}: {detail}" if detail else label
            if not text:
                return None

            created_at = pub_data.get("createdAt") or pub_data.get("created_at") or pub_data.get("timestamp")
            try:
                timestamp = int(created_at * 1000) if (created_at and float(created_at) < 10000000000) else (int(created_at) if created_at else int(time.time() * 1000))
            except Exception:
                timestamp = int(time.time() * 1000)

            raw_id = pub_data.get("id") or pub_data.get("messageId") or pub_data.get("msgId")
            if raw_id:
                msg_id = str(raw_id)
            else:
                msg_id = f"vk_{author_id}_{hash(text)}_{timestamp}"

            if msg_id in self._processed_msg_ids:
                return None

            self._processed_msg_ids[msg_id] = True
            if len(self._processed_msg_ids) > self._max_processed_ids:
                self._processed_msg_ids.popitem(last=False)

            badges_list = []
            if isinstance(raw_badges, list):
                for badge in raw_badges:
                    if isinstance(badge, dict):
                        ach = badge.get("achievement", {})
                        if isinstance(ach, dict):
                            ach_name = ach.get("name") or ach.get("type")
                            if ach_name:
                                badges_list.append(str(ach_name))

            if is_owner and "owner" not in badges_list:
                badges_list.append("owner")
            elif is_mod and "moderator" not in badges_list:
                badges_list.append("moderator")

            author = ChatAuthor(
                id=author_id,
                name=author_name,
                avatar_url=avatar_url,
                is_mod=is_mod,
                is_owner=is_owner,
                badges=badges_list
            )

            msg = ChatMessage(
                id=msg_id,
                platform=self.plugin.instance_id,
                author=author,
                text=text,
                timestamp=timestamp,
                is_history=is_history
            )
            if event_type:
                msg.is_event = True
                msg.event_type = event_type
            return msg
        except Exception as e:
            logger.error(f"VK Live Chat: ошибка разбора структуры сообщения: {e!r}")
            return None
