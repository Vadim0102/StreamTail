# UNTESTED MODULE
import asyncio
import json
import ssl
import time
import re
import inspect
from collections import OrderedDict
import websockets

from app.core.schemas import ChatMessage, ChatAuthor
from app.utils import http_client
from app.utils.logger import logger

# Регулярное выражение для поиска тегов эмодзи Kick вида [emote:12345:KickPog]
KICK_EMOTE_REGEX = re.compile(r'\[emote:(\d+):([^\]]+)\]', re.IGNORECASE)


def _replace_kick_emotes(text: str, extra_emotes_map: dict = None) -> str:
    """Преобразует теги эмодзи Kick и кастомные смайлы 7TV в HTML-теги <img ...>."""
    if not text:
        return text

    # 1. Замена официальных тегов эмодзи Kick [emote:12345:EmoteName]
    def replace_kick_match(match):
        e_id = match.group(1)
        e_name = match.group(2)
        e_url = f"https://files.kick.com/emotes/{e_id}/fullsize"
        return f'<img src="{e_url}" class="chat-emote" alt=":{e_name}:" title="{e_name}">'

    text = KICK_EMOTE_REGEX.sub(replace_kick_match, text)

    # 2. Замена кастомных смайлов (7TV для Kick / предзагруженные эмодзи)
    if extra_emotes_map:
        words = text.split(" ")
        new_words = []
        for word in words:
            clean_w = word.strip()
            if clean_w.startswith("<img") or clean_w.endswith(">"):
                new_words.append(word)
            elif clean_w in extra_emotes_map:
                e_url = extra_emotes_map[clean_w]
                new_words.append(f'<img src="{e_url}" class="chat-emote" alt=":{clean_w}:" title="{clean_w}">')
            else:
                new_words.append(word)
        text = " ".join(new_words)

    return text


class KickChatClient:
    def __init__(self, plugin):
        self.plugin = plugin
        self._task = None
        self._chat_running = False
        self._ws = None
        self._chatroom_id = None
        self._processed_msg_ids = OrderedDict()
        self._max_processed_ids = 1000
        self._extra_emotes = {}

    async def start(self):
        if self._chat_running:
            return
        self._chat_running = True
        self._task = asyncio.create_task(self._websocket_loop())
        logger.info("Kick Chat: запущен фоновый сокет-слушатель.")

    async def stop(self):
        self._chat_running = False
        if self._ws:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None
        if self._task:
            self._task.cancel()
            self._task = None
        logger.info("Kick Chat: сокет-слушатель остановлен.")

    async def _preload_channel_emotes(self, channel_slug: str):
        """Загружает кастомные эмодзи Kick и 7TV для Kick-канала."""
        if not channel_slug:
            return

        # 1. Смайлы самого канала Kick
        try:
            async with http_client.create_client(timeout=10.0) as client:
                resp = await client.get(f"https://kick.com/api/v1/channels/{channel_slug}", headers=self.plugin.headers)
                if resp.status_code == 200:
                    data = resp.json()
                    emotes = data.get("emotes", [])
                    count = 0
                    for e in emotes:
                        if isinstance(e, dict):
                            e_name = e.get("name")
                            e_id = e.get("id")
                            if e_name and e_id:
                                self._extra_emotes[e_name] = f"https://files.kick.com/emotes/{e_id}/fullsize"
                                count += 1
                    if count > 0:
                        logger.info(f"Kick Chat: Загружено {count} родных смайлов канала #{channel_slug}.")
        except Exception as e:
            logger.debug(f"Kick Chat: ошибка загрузки смайлов канала: {e!r}")

        # 2. 7TV Emotes API для Kick
        try:
            async with http_client.create_client(timeout=10.0) as client:
                resp = await client.get(f"https://7tv.io/v3/users/kick/{channel_slug}")
                if resp.status_code == 200:
                    data = resp.json()
                    emote_set = data.get("emote_set", {}).get("emotes", [])
                    count = 0
                    for e in emote_set:
                        if isinstance(e, dict):
                            e_name = e.get("name")
                            e_id = e.get("id")
                            if e_name and e_id:
                                self._extra_emotes[e_name] = f"https://cdn.7tv.app/emote/{e_id}/2x.webp"
                                count += 1
                    if count > 0:
                        logger.info(f"Kick Chat: Загружено {count} смайлов 7TV для Kick #{channel_slug}.")
        except Exception as e:
            logger.debug(f"Kick Chat: ошибка загрузки 7TV смайлов для Kick: {e!r}")

    async def _resolve_chatroom_id(self) -> str:
        slug = self.plugin.channel_slug
        if not slug:
            return ""
        try:
            async with http_client.create_client(timeout=10.0) as client:
                resp = await client.get(f"https://kick.com/api/v1/channels/{slug}", headers=self.plugin.headers)
                if resp.status_code == 200:
                    data = resp.json()
                    chatroom = data.get("chatroom", {})
                    if isinstance(chatroom, dict):
                        c_id = chatroom.get("id")
                        if c_id:
                            self._chatroom_id = str(c_id)
                            return str(c_id)
        except Exception as e:
            logger.debug(f"Kick Chat: не удалось получить chatroom_id для {slug}: {e!r}")
        return ""

    async def send_message(self, text: str, reply_parent_msg_id: str = None) -> bool:
        if not self.plugin.token:
            logger.warning("Kick Chat: Нет токена или кук для отправки сообщения.")
            return False

        if not self._chatroom_id:
            await self._resolve_chatroom_id()

        if not self._chatroom_id:
            logger.warning("Kick Chat: Не удалось определить chatroom_id.")
            return False

        url = f"https://kick.com/api/v2/messages/send/{self._chatroom_id}"
        headers = dict(self.plugin.headers)
        headers["Content-Type"] = "application/json"

        payload = {"content": text, "type": "message"}

        try:
            async with http_client.create_client(timeout=10.0) as client:
                resp = await client.post(url, headers=headers, json=payload)
                if resp.status_code in (200, 201):
                    logger.info("Kick Chat: сообщение успешно отправлено.")
                    return True
                else:
                    logger.error(f"Kick Chat: ошибка отправки (HTTP {resp.status_code}): {resp.text[:150]}")
        except Exception as e:
            logger.error(f"Kick Chat: исключение при отправке сообщения: {e!r}")

        return False

    async def _websocket_loop(self):
        backoff = 5

        while self._chat_running:
            try:
                slug = self.plugin.channel_slug
                if not slug:
                    await asyncio.sleep(5)
                    continue

                chatroom_id = await self._resolve_chatroom_id()
                if not chatroom_id:
                    await asyncio.sleep(10)
                    continue

                asyncio.create_task(self._preload_channel_emotes(slug))

                ssl_context = ssl.create_default_context()
                # Pusher WebSocket URL для Kick
                url = "wss://ws-us2.pusher.com/app/eb1d5f28d2d001d78d42?protocol=7&client=js&version=7.4.0&flash=false"

                ws_headers = {
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
                    "Origin": "https://kick.com"
                }

                sig = inspect.signature(websockets.connect)
                connect_kwargs = {}
                if "additional_headers" in sig.parameters:
                    connect_kwargs["additional_headers"] = ws_headers
                else:
                    connect_kwargs["extra_headers"] = ws_headers

                proxy = http_client.get_proxy_settings()
                if proxy:
                    sock = await asyncio.get_running_loop().run_in_executor(
                        None, http_client.connect_via_proxy_sync, "ws-us2.pusher.com", 443, proxy
                    )
                    ws = await websockets.connect(
                        url,
                        sock=sock,
                        ssl=ssl_context,
                        server_hostname="ws-us2.pusher.com",
                        **connect_kwargs
                    )
                else:
                    ws = await websockets.connect(url, ssl=ssl_context, **connect_kwargs)

                self._ws = ws
                backoff = 5

                # Подписываемся на события чатрума Kick
                sub_payload = {
                    "event": "pusher:subscribe",
                    "data": {
                        "auth": "",
                        "channel": f"chatrooms.{chatroom_id}.v2"
                    }
                }
                await ws.send(json.dumps(sub_payload))
                logger.info(f"Kick Chat: Успешная подписка на Pusher канал chatrooms.{chatroom_id}.v2!")

                from app.core.service_container import container
                bus = container.get("event_bus")
                if bus:
                    bus.emit("chat.history_loaded", {"platform": "kick"})

                async for raw_message in ws:
                    if not self._chat_running:
                        break

                    data = json.loads(raw_message)
                    event = data.get("event")

                    if event == "pusher:ping":
                        await ws.send(json.dumps({"event": "pusher:pong", "data": {}}))
                        continue

                    if event == "App\\Events\\ChatMessageEvent":
                        self._handle_chat_message_event(data.get("data"))

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Kick Chat: сбой сокета: {e!r}. Реконнект через {backoff}с...")
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 120)
            finally:
                self._ws = None

    def _handle_chat_message_event(self, raw_data):
        if not raw_data:
            return

        try:
            if isinstance(raw_data, str):
                msg_obj = json.loads(raw_data)
            else:
                msg_obj = raw_data

            msg_id = str(msg_obj.get("id") or f"kick_{int(time.time() * 1000)}")
            if msg_id in self._processed_msg_ids:
                return

            self._processed_msg_ids[msg_id] = True
            if len(self._processed_msg_ids) > self._max_processed_ids:
                self._processed_msg_ids.popitem(last=False)

            content = msg_obj.get("content", "").strip()
            if not content:
                return

            # Парсинг эмодзи Kick и 7TV
            content = _replace_kick_emotes(content, self._extra_emotes)

            sender = msg_obj.get("sender", {})
            user_id = str(sender.get("id") or "")
            username = sender.get("username") or sender.get("slug") or "User"

            identity = sender.get("identity", {})
            raw_badges = identity.get("badges", [])

            badges_list = []
            is_owner = False
            is_mod = False

            if isinstance(raw_badges, list):
                for b in raw_badges:
                    if isinstance(b, dict):
                        b_type = b.get("type", "").lower()
                        if b_type in ("broadcaster", "owner"):
                            is_owner = True
                            badges_list.append("owner")
                        elif b_type in ("moderator", "mod"):
                            is_mod = True
                            badges_list.append("moderator")
                        elif b_type in ("subscriber", "sub"):
                            badges_list.append("subscriber")

            if is_owner:
                is_mod = True

            author = ChatAuthor(
                id=user_id,
                name=username,
                is_mod=is_mod,
                is_owner=is_owner,
                is_sub="subscriber" in badges_list,
                badges=badges_list
            )

            chat_msg = ChatMessage(
                id=msg_id,
                platform="kick",
                author=author,
                text=content,
                timestamp=int(time.time() * 1000),
                is_history=False
            )

            from app.core.service_container import container
            bus = container.get("event_bus")
            if bus:
                bus.emit("chat.message_received", chat_msg.to_dict())

        except Exception as e:
            logger.error(f"Kick Chat: ошибка разбора ChatMessageEvent: {e!r}")
