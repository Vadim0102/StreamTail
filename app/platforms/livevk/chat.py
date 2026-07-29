import asyncio
import json
import ssl
import time
import websockets
from app.core.schemas import ChatMessage, ChatAuthor
from app.utils import http_client
from app.utils.logger import logger


class LiveVKChatClient:
    """Асинхронный клиент чата VK Video Live / VK Play Live (Centrifugo WebSocket)."""

    def __init__(self, plugin):
        self.plugin = plugin
        self._task = None
        self._ping_task = None
        self._running = False
        self._ws = None
        self._processed_msg_ids = set()

    async def start(self):
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._websocket_loop())
        logger.info("VK Live Chat: запущен фоновый WebSocket-слушатель (Centrifugo).")

    async def stop(self):
        self._running = False
        if self._ws:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None

        if self._ping_task:
            self._ping_task.cancel()
            self._ping_task = None

        if self._task:
            self._task.cancel()
            self._task = None

        logger.info("VK Live Chat: WebSocket-слушатель остановлен.")

    async def _websocket_loop(self):
        backoff = 5

        while self._running:
            try:
                owner_id = self.plugin.owner_id
                if not owner_id:
                    await asyncio.sleep(5)
                    continue

                ws_url, channel_id, token_val = await self._get_chat_connection_info(owner_id)
                if not ws_url or not channel_id:
                    await asyncio.sleep(10)
                    continue

                ssl_context = ssl.create_default_context()

                headers = {
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
                    "Origin": "https://live.vkvideo.ru"
                }

                import inspect
                sig = inspect.signature(websockets.connect)
                connect_kwargs = {}
                if "additional_headers" in sig.parameters:
                    connect_kwargs["additional_headers"] = headers
                else:
                    connect_kwargs["extra_headers"] = headers

                proxy = http_client.get_proxy_settings()
                if proxy:
                    parsed_url = websockets.uri.parse_uri(ws_url)
                    sock = await asyncio.get_running_loop().run_in_executor(
                        None, http_client.connect_via_proxy_sync, parsed_url.host, parsed_url.port or 443, proxy
                    )
                    ws = await websockets.connect(
                        ws_url,
                        sock=sock,
                        ssl=ssl_context,
                        server_hostname=parsed_url.host,
                        **connect_kwargs
                    )
                else:
                    ws = await websockets.connect(ws_url, ssl=ssl_context, **connect_kwargs)

                self._ws = ws
                backoff = 5

                await self._send_connect_and_subscribe(ws, channel_id, token_val)

                async for raw_msg in ws:
                    if not self._running:
                        break
                    try:
                        data = json.loads(raw_msg)
                        self._handle_ws_message(data)
                    except Exception as ex:
                        logger.debug(f"VK Live Chat: ошибка разбора пакета: {ex!r}")

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"VK Live Chat: сбой сокета: {e!r}. Реконнект через {backoff}с...")
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60)
            finally:
                self._ws = None

    async def _get_chat_connection_info(self, owner_id: str) -> tuple[str, str, str]:
        """Получает параметры подключения к чату из публичного API VK Live."""
        try:
            async with http_client.create_client(timeout=10.0) as client:
                url = f"https://api.live.vkvideo.ru/v1/blog/{owner_id}/public_video_stream"
                resp = await client.get(url, headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
                })
                if resp.status_code == 200:
                    data = resp.json()
                    chat_channel = (
                        data.get("chatChannel") or
                        data.get("chat", {}).get("channel") or
                        data.get("channel", {}).get("chatChannel") or
                        data.get("public_video_stream", {}).get("chatChannel")
                    )
                    ws_url = (
                        data.get("webSocketUrl") or
                        data.get("chat", {}).get("webSocketUrl") or
                        "wss://pubsub.live.vkvideo.ru/connection/websocket"
                    )
                    token_val = data.get("chatToken") or data.get("chat", {}).get("token") or ""

                    author_nick = (
                        data.get("author", {}).get("displayName") or
                        data.get("author", {}).get("nick") or
                        data.get("channel", {}).get("title")
                    )
                    if author_nick:
                        tdata = self.plugin.token_data
                        tdata["broadcaster_name"] = author_nick
                        from app.auth.token_store import set_token
                        set_token("livevk", tdata)

                    if chat_channel:
                        logger.info(f"VK Live Chat: успешно получен чат-канал {chat_channel} для {owner_id}")
                        return ws_url, chat_channel, token_val
                else:
                    logger.warning(f"VK Live Chat: API ответил HTTP {resp.status_code} для канала {owner_id}")
        except Exception as e:
            logger.error(f"VK Live Chat: ошибка получения параметров чата для {owner_id}: {e!r}")
        return "", "", ""

    async def _send_connect_and_subscribe(self, ws, channel_id: str, token_val: str):
        connect_req = {"id": 1, "connect": {}}
        if token_val:
            connect_req["connect"]["token"] = token_val

        await ws.send(json.dumps(connect_req))
        await asyncio.sleep(0.1)

        sub_req = {
            "id": 2,
            "subscribe": {
                "channel": channel_id
            }
        }
        await ws.send(json.dumps(sub_req))

    def _handle_ws_message(self, data: dict):
        if not data or data == {}:
            if self._ws:
                asyncio.create_task(self._ws.send("{}"))
            return

        pubs = []

        if "push" in data and "pub" in data["push"]:
            p = data["push"]["pub"].get("data")
            if p:
                pubs.append(p)
        elif "result" in data:
            res = data["result"]
            if "pub" in res and "data" in res["pub"]:
                p = res["pub"].get("data")
                if p:
                    pubs.append(p)
            if "publications" in res and isinstance(res["publications"], list):
                for pub_item in res["publications"]:
                    p = pub_item.get("data")
                    if p:
                        pubs.append(p)

        for pub_data in pubs:
            if not isinstance(pub_data, dict):
                continue

            msg_type = pub_data.get("type")
            payload = pub_data.get("data") or {}

            if msg_type in ("message", "chat_message") and isinstance(payload, dict):
                self._process_chat_message(payload)
            elif isinstance(pub_data, dict) and ("author" in pub_data or "user" in pub_data) and "data" in pub_data:
                self._process_chat_message(pub_data)

    def _extract_text(self, data_list) -> str:
        if isinstance(data_list, str):
            return data_list.strip()

        if not isinstance(data_list, list):
            return ""

        text_parts = []
        for block in data_list:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text":
                content = block.get("content", "")
                if content:
                    try:
                        parsed_content = json.loads(content)
                        if isinstance(parsed_content, list) and len(parsed_content) > 0:
                            part = str(parsed_content[0]).strip()
                            if part:
                                text_parts.append(part)
                        elif isinstance(parsed_content, str):
                            text_parts.append(parsed_content.strip())
                    except Exception:
                        text_parts.append(str(content).strip())

        return " ".join(text_parts).strip()

    def _process_chat_message(self, payload: dict):
        from app.core.service_container import container
        bus = container.get("event_bus")
        if not bus:
            return

        msg_id = str(payload.get("id") or f"vk_{int(time.time() * 1000)}")

        if msg_id in self._processed_msg_ids:
            return
        self._processed_msg_ids.add(msg_id)
        if len(self._processed_msg_ids) > 1000:
            self._processed_msg_ids.clear()

        raw_blocks = payload.get("data") or []
        text = self._extract_text(raw_blocks)
        if not text:
            return

        author_data = payload.get("author") or payload.get("user") or {}
        user_id = str(author_data.get("id") or "")
        user_name = (
            author_data.get("displayName") or
            author_data.get("nick") or
            author_data.get("name") or
            "Anonymous"
        )
        avatar_url = author_data.get("avatarUrl")

        is_owner = author_data.get("isOwner", False)
        if not is_owner and self.plugin.owner_id:
            if user_id.lower() == self.plugin.owner_id.lower() or user_name.lower() == self.plugin.owner_id.lower():
                is_owner = True

        if is_owner and text in self.plugin._sent_messages_cache:
            self.plugin._sent_messages_cache.remove(text)
            logger.debug(f"VK Live Chat: Отфильтровано собственное дублирующее сообщение: '{text}'")
            return

        is_mod = is_owner or author_data.get("isChatModerator", False) or author_data.get("isChannelModerator", False)

        badges = []
        if is_owner:
            badges.append("owner")
        elif is_mod:
            badges.append("moderator")

        raw_badges = author_data.get("badges") or []
        for b in raw_badges:
            if isinstance(b, dict):
                ach = b.get("achievement") or {}
                if ach.get("name") == "subscriber" or ach.get("type") == "subscriber":
                    badges.append("subscriber")

        author = ChatAuthor(
            id=user_id,
            name=user_name,
            avatar_url=avatar_url,
            is_owner=is_owner,
            is_mod=is_mod,
            is_sub="subscriber" in badges,
            badges=badges
        )

        created_ts = payload.get("createdAt")
        try:
            timestamp = int(created_ts * 1000) if created_ts else int(time.time() * 1000)
        except Exception:
            timestamp = int(time.time() * 1000)

        chat_msg = ChatMessage(
            id=msg_id,
            platform="livevk",
            author=author,
            text=text,
            timestamp=timestamp
        )

        bus.emit("chat.message_received", chat_msg.to_dict())
