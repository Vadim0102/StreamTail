import asyncio
import threading
import time
import pytchat
from app.core.schemas import ChatMessage, ChatAuthor
from app.utils.logger import logger


def _extract_youtube_message_text(c, emotes_cache: dict = None) -> str:
    """Извлекает текст сообщения и заменяет эмодзи YouTube на HTML-теги <img ...>."""
    message_text = ""

    # 1. Пробуем собрать из c.messageEx (если доступен список элементов сообщения)
    if hasattr(c, "messageEx") and isinstance(c.messageEx, list) and c.messageEx:
        parts = []
        for item in c.messageEx:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                e_name = item.get("name") or "emote"
                e_url = item.get("url") or ""
                clean_name = e_name.strip(":")
                if e_url:
                    if emotes_cache is not None:
                        emotes_cache[e_name] = e_url
                        emotes_cache[f":{clean_name}:"] = e_url
                    parts.append(f'<img src="{e_url}" class="chat-emote" alt=":{clean_name}:" title="{clean_name}">')
                else:
                    parts.append(f":{clean_name}:")
        if parts:
            message_text = "".join(parts)

    if not message_text:
        message_text = getattr(c, "message", "")

    # 2. Пополняем кэш эмодзи и производим замену через c.emotes
    if hasattr(c, "emotes") and c.emotes:
        for e in c.emotes:
            if isinstance(e, dict):
                e_name = e.get("name") or ""
                e_url = e.get("url") or ""
            else:
                e_name = getattr(e, "name", "")
                e_url = getattr(e, "url", "")

            if e_name and e_url:
                clean_name = e_name.strip(":")
                if emotes_cache is not None:
                    emotes_cache[e_name] = e_url
                    emotes_cache[f":{clean_name}:"] = e_url

                img_tag = f'<img src="{e_url}" class="chat-emote" alt=":{clean_name}:" title="{clean_name}">'
                if e_name in message_text:
                    message_text = message_text.replace(e_name, img_tag)
                elif f":{clean_name}:" in message_text:
                    message_text = message_text.replace(f":{clean_name}:", img_tag)

    return message_text


class YouTubeChatClient:
    def __init__(self, plugin):
        self.plugin = plugin
        self._thread = None
        self._chat_running = False
        self._main_loop = None
        self._youtube_emotes_cache = {}

    async def start(self):
        if self._chat_running:
            return
        self._chat_running = True
        self._main_loop = asyncio.get_running_loop()

        asyncio.create_task(self._load_initial_history())

        self._thread = threading.Thread(target=self._chat_thread_loop, daemon=True)
        self._thread.start()
        logger.info("YouTube Chat: запущен фоновый поток pytchat.")

    async def _load_initial_history(self):
        await asyncio.sleep(1)
        if not self.plugin.token:
            self._emit_history_loaded()
            return

        logger.info("YouTube Chat: загрузка начальной истории чата через API v3...")
        try:
            items = await self.plugin.api_client.fetch_chat_history(self.plugin.broadcast_id)
            if items:
                for item in items:
                    msg = self._parse_api_message(item, is_history=True)
                    if msg:
                        self._emit_message(msg)
        except Exception as e:
            logger.error(f"YouTube Chat: ошибка загрузки истории чата через API v3: {e!r}")
        finally:
            self._emit_history_loaded()

    def _emit_history_loaded(self):
        from app.core.service_container import container
        bus = container.get("event_bus")
        if bus:
            bus.emit("chat.history_loaded", {"platform": "youtube"})

    def _parse_api_message(self, item: dict, is_history: bool = False) -> ChatMessage | None:
        try:
            snippet = item.get("snippet", {})
            author_details = item.get("authorDetails", {})

            is_owner = author_details.get("isChatOwner", False)
            is_mod = author_details.get("isChatModerator", False) or is_owner
            is_sub = author_details.get("isChatSponsor", False)

            badges = []
            if is_owner:
                badges.append("owner")
            elif is_mod:
                badges.append("moderator")
            if is_sub:
                badges.append("subscriber")

            author_id = author_details.get("channelId", "")
            author_name = author_details.get("displayName", "Anonymous")

            if author_name.startswith("@"):
                author_name = author_name[1:]

            author = ChatAuthor(
                id=author_id,
                name=author_name,
                avatar_url=author_details.get("profileImageUrl"),
                is_mod=is_mod,
                is_sub=is_sub,
                is_owner=is_owner,
                badges=badges
            )

            published_at = snippet.get("publishedAt", "")
            try:
                import datetime
                ts_str = published_at.replace("Z", "+00:00")
                dt = datetime.datetime.fromisoformat(ts_str)
                timestamp = int(dt.timestamp() * 1000)
            except Exception:
                timestamp = int(time.time() * 1000)

            msg_text = snippet.get("textMessageDetails", {}).get("messageText", "") if "textMessageDetails" in snippet else snippet.get("displayMessage", "")
            msg_id = item.get("id", "")

            # Подстановка известных URL эмодзи из кэша
            if self._youtube_emotes_cache and msg_text:
                for e_name, e_url in self._youtube_emotes_cache.items():
                    clean_name = e_name.strip(":")
                    img_tag = f'<img src="{e_url}" class="chat-emote" alt=":{clean_name}:" title="{clean_name}">'
                    if e_name in msg_text:
                        msg_text = msg_text.replace(e_name, img_tag)
                    elif f":{clean_name}:" in msg_text:
                        msg_text = msg_text.replace(f":{clean_name}:", img_tag)

            return ChatMessage(
                id=msg_id,
                platform="youtube",
                author=author,
                text=msg_text,
                timestamp=timestamp,
                is_history=is_history
            )
        except Exception as e:
            logger.error(f"YouTube Chat: ошибка парсинга сообщения из истории: {e!r}")
            return None

    def _parse_message(self, c, is_history: bool = False) -> ChatMessage | None:
        try:
            author_obj = c.author
            badges_list = []

            is_owner = getattr(author_obj, "isChatOwner", False)
            is_mod = getattr(author_obj, "isChatModerator", False) or is_owner
            is_sub = getattr(author_obj, "isChatSponsor", False)

            message_text = _extract_youtube_message_text(c, self._youtube_emotes_cache)

            if is_owner and message_text in self.plugin._sent_messages_cache:
                self.plugin._sent_messages_cache.remove(message_text)
                logger.debug(f"YouTube Chat: отфильтровано дублирующее собственное сообщение: '{message_text}'")
                return None

            if is_owner:
                badges_list.append("owner")
            elif is_mod:
                badges_list.append("moderator")
            if is_sub:
                badges_list.append("subscriber")

            author_id = getattr(author_obj, "channelId", "")
            author_name = getattr(author_obj, "name", "Anonymous")
            if author_name.startswith("@"):
                author_name = author_name[1:]

            author = ChatAuthor(
                id=author_id,
                name=author_name,
                avatar_url=getattr(author_obj, "imageUrl", None),
                is_mod=is_mod,
                is_sub=is_sub,
                is_owner=is_owner,
                badges=badges_list
            )

            timestamp = getattr(c, "timestamp", int(time.time() * 1000))
            msg_id = getattr(c, "id", f"yt_{int(time.time() * 1000)}")

            return ChatMessage(
                id=msg_id,
                platform="youtube",
                author=author,
                text=message_text,
                timestamp=timestamp,
                is_history=is_history
            )
        except Exception as e:
            logger.error(f"YouTube Chat: ошибка парсинга сообщения pytchat: {e!r}")
            return None

    def _emit_message(self, msg: ChatMessage):
        if msg.id:
            self.plugin._chat_history_cache[msg.id] = {
                "author_id": msg.author.id,
                "text": msg.text,
                "timestamp": msg.timestamp
            }
            if len(self.plugin._chat_history_cache) > 150:
                first_key = next(iter(self.plugin._chat_history_cache))
                self.plugin._chat_history_cache.pop(first_key, None)

        from app.core.service_container import container
        bus = container.get("event_bus")
        if bus:
            bus.emit("chat.message_received", msg.to_dict())

    async def stop(self):
        self._chat_running = False
        logger.info("YouTube Chat: остановка фонового потока pytchat.")

    async def _resolve_broadcast_id(self) -> str:
        raw_bid = self.plugin.broadcast_id
        if not raw_bid:
            return ""
        from app.platforms.youtube.plugin import resolve_youtube_live_from_url
        bid = await resolve_youtube_live_from_url(raw_bid)
        return bid

    def _chat_thread_loop(self):
        last_logged_bid = None
        failed_attempts = 0

        while self._chat_running:
            broadcast_id = ""
            try:
                if self._main_loop and self._main_loop.is_running():
                    future = asyncio.run_coroutine_threadsafe(
                        self._resolve_broadcast_id(), self._main_loop
                    )
                    broadcast_id = future.result(timeout=10)
            except Exception:
                broadcast_id = self.plugin.broadcast_id

            if not broadcast_id:
                time.sleep(5)
                continue

            if broadcast_id != last_logged_bid:
                logger.info(f"YouTube Chat: подключение к трансляции ID={broadcast_id}...")
                last_logged_bid = broadcast_id
                failed_attempts = 0

            try:
                chat = pytchat.create(video_id=broadcast_id, interruptable=False)
                first_poll = True
                poll_count = 0

                while self._chat_running and chat.is_alive():
                    data = chat.get()
                    if data and data.items:
                        for c in data.items:
                            msg = self._parse_message(c, is_history=first_poll)
                            if msg:
                                self._main_loop.call_soon_threadsafe(self._emit_message, msg)
                        first_poll = False

                    poll_count += 1
                    time.sleep(0.1)

                if poll_count > 5:
                    failed_attempts = 0
                else:
                    failed_attempts += 1

            except Exception as e:
                failed_attempts += 1
                if failed_attempts == 1:
                    logger.warning(f"YouTube Chat: не удалось подключиться к чату {broadcast_id}: {e!r}")
                elif failed_attempts % 10 == 0:
                    logger.debug(f"YouTube Chat: повторные попытки подключения к {broadcast_id} ({failed_attempts} сбоев)")

            if not self._chat_running:
                break

            sleep_time = 15 if failed_attempts > 0 else 5
            time.sleep(sleep_time)
