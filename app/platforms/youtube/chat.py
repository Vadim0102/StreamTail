import asyncio
import threading
import time
import datetime
import re
import httpx
import pytchat
from types import SimpleNamespace
from collections import OrderedDict
from app.core.schemas import ChatMessage, ChatAuthor
from app.utils import http_client
from app.utils.logger import logger
from app.utils import raw_log
from app.utils.emotes import build_emote_img, replace_emote_substrings
from app.platforms.youtube.api_quota import quota_error


try:
    _parse_pytchat_raw_action = pytchat.parse_raw_chat_action
except AttributeError:
    try:
        from pytchat.processors.raw_parser import parse_raw_chat_action as _parse_pytchat_raw_action
    except ImportError:
        _parse_pytchat_raw_action = None


class _RawPytchatProcessor:
    def process(self, components):
        return components


def _parse_raw_action(action: dict) -> dict | None:
    if _parse_pytchat_raw_action:
        return _parse_pytchat_raw_action(action)
    if not isinstance(action, dict):
        return None

    pending = [action]
    while pending:
        current = pending.pop()
        if isinstance(current, dict):
            entity = current.get("emojiFountainDataEntity")
            if isinstance(entity, dict):
                return {
                    "type": "emoji_fountain_update",
                    "reactionBuckets": entity.get("reactionBuckets") or [],
                    "updateTimeUsec": entity.get("updateTimeUsec"),
                }
            if "reactionBuckets" in current and "updateTimeUsec" in current:
                return {
                    "type": "emoji_fountain_update",
                    "reactionBuckets": current.get("reactionBuckets") or [],
                    "updateTimeUsec": current.get("updateTimeUsec"),
                }
            pending.extend(current.values())
        elif isinstance(current, list):
            pending.extend(current)

    item = (action.get("addChatItemAction") or {}).get("item")
    if not isinstance(item, dict):
        return None
    renderer = next(
        (
            item[key] for key in (
                "liveChatTextMessageRenderer",
                "liveChatPaidMessageRenderer",
                "liveChatPaidStickerRenderer",
                "liveChatMembershipItemRenderer",
                "liveChatDonationAnnouncementRenderer",
                "liveChatViewerEngagementMessageRenderer",
                "liveChatModeChangeMessageRenderer",
                "liveChatSponsorshipsGiftPurchaseAnnouncementRenderer",
                "liveChatSponsorshipsGiftRedemptionAnnouncementRenderer",
            )
            if isinstance(item.get(key), dict)
        ),
        None,
    )
    if not renderer:
        return None

    message_runs = (renderer.get("message") or {}).get("runs") or []
    message_ex, message_parts = [], []
    for run in message_runs:
        if not isinstance(run, dict):
            continue
        emoji = run.get("emoji")
        if isinstance(emoji, dict):
            shortcuts = emoji.get("shortcuts") or []
            shortcut = str(shortcuts[0] if shortcuts else emoji.get("emojiId") or "")
            thumbs = (emoji.get("image") or {}).get("thumbnails") or []
            payload = {
                "emojiId": emoji.get("emojiId"),
                "text": shortcut,
                "url": (thumbs[0].get("url") if thumbs else ""),
            }
            message_ex.append(payload)
            message_parts.append(shortcut)
        elif run.get("text"):
            message_ex.append(run["text"])
            message_parts.append(run["text"])
    if not message_parts:
        text = (renderer.get("message") or {}).get("text", "")
        message_ex.append(text)
        message_parts.append(text)

    photos = (renderer.get("authorPhoto") or {}).get("thumbnails") or []
    timestamp = renderer.get("timestampUsec", action.get("timestampUsec"))
    try:
        timestamp = int(timestamp) if timestamp is not None else None
    except (TypeError, ValueError):
        timestamp = None
    author_name = (renderer.get("authorName") or {}).get("simpleText", "")
    return {
        "type": "textMessage",
        "id": renderer.get("id"),
        "message": "".join(str(part) for part in message_parts),
        "messageEx": message_ex,
        "timestampUsec": timestamp,
        "author": {
            "name": author_name,
            "channelId": renderer.get("authorExternalChannelId"),
            "photoUrl": photos[-1].get("url", "") if photos else "",
        },
    }


YOUTUBE_EVENT_TYPES = {
    "superChatEvent": "Суперчат",
    "superStickerEvent": "Суперстикер",
    "newSponsorEvent": "Новое спонсорство",
    "memberMilestoneChatEvent": "Сообщение участника",
    "membershipGiftingEvent": "Подарок участника",
    "giftMembershipReceivedEvent": "Получена подарочная подписка",
}


def _extract_youtube_message_text(c, emotes_cache: dict = None) -> str:
    message_text = ""

    if hasattr(c, "messageEx") and isinstance(c.messageEx, list) and c.messageEx:
        parts = []
        for item in c.messageEx:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                e_name = item.get("name") or item.get("text") or item.get("emojiId") or "emote"
                e_url = item.get("url") or ""
                clean_name = e_name.strip(":")
                if e_url:
                    if emotes_cache is not None:
                        emotes_cache[e_name] = e_url
                        emotes_cache[f":{clean_name}:"] = e_url
                    parts.append(build_emote_img(e_url, clean_name))
                else:
                    parts.append(f":{clean_name}:")
        if parts:
            message_text = "".join(parts)

    if not message_text:
        message_text = getattr(c, "message", "")

    if hasattr(c, "emotes") and c.emotes:
        local_emotes: dict = {}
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

                local_emotes[e_name] = e_url
                local_emotes[f":{clean_name}:"] = e_url

        # Один проход вне уже готовых <img>: раньше повторный str.replace по двум ключам
        # на один смайл вкладывал <img> внутрь alt="..." предыдущего тега.
        message_text = replace_emote_substrings(message_text, local_emotes)

    return message_text


class YouTubeChatClient:
    def __init__(self, plugin):
        self.plugin = plugin
        self._thread = None
        self._api_poll_task = None
        self._chat_running = False
        self._main_loop = None
        self._pytchat_active = False  # Флаг активности pytchat
        self._youtube_emotes_cache = {}
        self._processed_msg_ids = OrderedDict()
        self._processed_content_keys = OrderedDict()
        self._sent_echoes = OrderedDict()
        self._max_processed_ids = 1000

    @staticmethod
    def _normalize_text(text: str) -> str:
        clean = re.sub(r'<img[^>]*alt="([^"]*)"[^>]*>', r"\1", text or "")
        clean = re.sub(r"<[^>]*>", "", clean)
        return re.sub(r"\s+", " ", clean).strip().casefold()

    def register_sent_message(self, text: str) -> None:
        key = self._normalize_text(text)
        if key:
            self._sent_echoes[key] = time.monotonic()
            self._sent_echoes.move_to_end(key)
            while len(self._sent_echoes) > 50:
                self._sent_echoes.popitem(last=False)

    def _is_broadcast_owner(self, author_id: str, reported_owner: bool) -> bool:
        broadcast_owner_id = getattr(self.plugin, "_broadcast_owner_id", "")
        if broadcast_owner_id:
            return bool(author_id and author_id == broadcast_owner_id)
        return bool(reported_owner)

    async def start(self):
        if self._chat_running:
            return
        self._chat_running = True
        self._main_loop = asyncio.get_running_loop()

        asyncio.create_task(self._load_initial_history())

        # Свой stop_event на каждый поток: иначе при быстром stop()->start() старый поток,
        # проснувшись, видел _chat_running=True и работал параллельно с новым
        self._thread_stop = threading.Event()
        self._thread = threading.Thread(target=self._chat_thread_loop, args=(self._thread_stop,), daemon=True)
        self._thread.start()

        self._api_poll_task = asyncio.create_task(self._api_chat_poll_loop())

        logger.info("YouTube Chat: запущен гибридный pytchat/API v3 слушатель.")

    async def stop(self):
        self._chat_running = False
        self._pytchat_active = False
        stop_event = getattr(self, "_thread_stop", None)
        if stop_event is not None:
            stop_event.set()
        if self._api_poll_task:
            self._api_poll_task.cancel()
            self._api_poll_task = None
        self._thread = None
        logger.info("YouTube Chat: остановка фонового слушателя.")

    async def _resolve_broadcast_id(self) -> str:
        raw_bid = self.plugin.broadcast_id
        if len(raw_bid) == 11 and "/" not in raw_bid and not raw_bid.startswith("@"):
            return raw_bid

        # 1. Пробуем определить 11-символьный video_id из URL/хэндла канала через HTML
        if raw_bid:
            from app.platforms.youtube.plugin import resolve_youtube_live_from_url
            bid = await resolve_youtube_live_from_url(raw_bid)
            if len(bid) == 11 and "/" not in bid:
                self.plugin._auto_broadcast_id = bid
                return bid

        # 2. Если по URL не нашли, запрашиваем активный стрим через API v3 (если есть токен)
        if self.plugin.token:
            if not await self.plugin._ensure_token_valid():
                raise RuntimeError("YouTube OAuth token is invalid and could not be refreshed.")
            from app.auth.youtube_auth import _fetch_broadcast_id
            bid = await _fetch_broadcast_id(self.plugin.token)
            if bid and len(bid) == 11:
                self.plugin._auto_broadcast_id = bid
                return bid

        return ""

    async def _load_initial_history(self):
        await asyncio.sleep(1)
        if not self.plugin.token:
            self._emit_history_loaded()
            return

        logger.info("YouTube Chat: загрузка начальной истории чата через API v3...")
        try:
            broadcast_id = await self._resolve_broadcast_id()
            if broadcast_id:
                items = await self.plugin.api_client.fetch_chat_history(broadcast_id)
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
            bus.emit("chat.history_loaded", {"platform": self.plugin.instance_id})

    def _parse_api_message(self, item: dict, is_history: bool = False) -> ChatMessage | None:
        try:
            snippet = item.get("snippet", {})
            author_details = item.get("authorDetails", {})

            author_id = author_details.get("channelId", "")
            is_owner = self._is_broadcast_owner(author_id, author_details.get("isChatOwner", False))
            is_mod = author_details.get("isChatModerator", False) or is_owner
            is_sub = author_details.get("isChatSponsor", False)

            badges = []
            if is_owner:
                badges.append("owner")
            elif is_mod:
                badges.append("moderator")
            if is_sub:
                badges.append("subscriber")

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
                ts_str = published_at.replace("Z", "+00:00")
                dt = datetime.datetime.fromisoformat(ts_str)
                timestamp = int(dt.timestamp() * 1000)
            except Exception:
                timestamp = int(time.time() * 1000)

            msg_text = snippet.get("textMessageDetails", {}).get("messageText", "") if "textMessageDetails" in snippet else snippet.get("displayMessage", "")
            event_type = snippet.get("type", "")
            if event_type in YOUTUBE_EVENT_TYPES:
                detail_keys = {
                    "superChatEvent": "superChatDetails",
                    "superStickerEvent": "superStickerDetails",
                    "newSponsorEvent": "newSponsorDetails",
                    "memberMilestoneChatEvent": "memberMilestoneChatDetails",
                    "membershipGiftingEvent": "membershipGiftingDetails",
                    "giftMembershipReceivedEvent": "giftMembershipReceivedDetails",
                }
                details = snippet.get(detail_keys[event_type], {}) or {}
                amount = details.get("amountDisplayString") or details.get("memberLevelName") or ""
                comment = details.get("userComment") or msg_text or ""
                event_parts = [YOUTUBE_EVENT_TYPES[event_type]]
                if amount:
                    event_parts.append(str(amount))
                if comment and comment not in event_parts:
                    event_parts.append(str(comment))
                msg_text = ": ".join((event_parts[0], " — ".join(event_parts[1:]))) if len(event_parts) > 1 else event_parts[0]
            msg_id = item.get("id", "")

            if self._youtube_emotes_cache and msg_text:
                msg_text = replace_emote_substrings(msg_text, self._youtube_emotes_cache)

            msg = ChatMessage(
                id=msg_id,
                platform=self.plugin.instance_id,
                author=author,
                text=msg_text,
                timestamp=timestamp,
                is_history=is_history
            )
            if event_type in YOUTUBE_EVENT_TYPES:
                msg.is_event = True
                msg.event_type = event_type
            return msg
        except Exception as e:
            logger.error(f"YouTube Chat: ошибка парсинга сообщения из истории: {e!r}")
            return None

    def _parse_message(self, c, is_history: bool = False) -> ChatMessage | None:
        try:
            author_obj = c.author
            badges_list = []

            author_id = getattr(author_obj, "channelId", "")
            is_owner = self._is_broadcast_owner(author_id, getattr(author_obj, "isChatOwner", False))
            is_mod = getattr(author_obj, "isChatModerator", False) or is_owner
            is_sub = getattr(author_obj, "isChatSponsor", False)

            message_text = _extract_youtube_message_text(c, self._youtube_emotes_cache)

            if is_owner:
                badges_list.append("owner")
            elif is_mod:
                badges_list.append("moderator")
            if is_sub:
                badges_list.append("subscriber")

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

            timestamp = int(time.time() * 1000)
            c_ts = getattr(c, "timestamp", None)
            if c_ts:
                try:
                    if isinstance(c_ts, (int, float)):
                        timestamp = int(c_ts) if c_ts > 10000000000 else int(c_ts * 1000)
                    elif str(c_ts).isdigit():
                        v = int(c_ts)
                        timestamp = v if v > 10000000000 else (v * 1000)
                except Exception:
                    pass

            msg_id = getattr(c, "id", f"yt_{int(time.time() * 1000)}")

            return ChatMessage(
                id=msg_id,
                platform=self.plugin.instance_id,
                author=author,
                text=message_text,
                timestamp=timestamp,
                is_history=is_history
            )
        except Exception as e:
            logger.error(f"YouTube Chat: ошибка парсинга сообщения pytchat: {e!r}")
            return None

    def _parse_raw_message(self, action: dict, is_history: bool = False) -> ChatMessage | None:
        try:
            event = _parse_raw_action(action)
            if not isinstance(event, dict) or event.get("type") != "textMessage":
                return None

            renderer = self._find_raw_message_renderer(action)
            renderer_type = self._find_raw_event_type(action)
            if renderer_type:
                event["message"] = self._format_raw_event(renderer, event, renderer_type)
                event["messageEx"] = [event["message"]]

            author_data = event.get("author") or {}
            author_id = str(author_data.get("channelId") or "")
            badges = renderer.get("authorBadges", []) if renderer else []
            badge_names = []
            for badge in badges:
                renderer_badge = badge.get("liveChatAuthorBadgeRenderer", {}) if isinstance(badge, dict) else {}
                badge_names.append(str(
                    renderer_badge.get("tooltip")
                    or renderer_badge.get("icon", {}).get("iconType", "")
                ).casefold())
            is_owner = self._is_broadcast_owner(author_id, any("owner" in name for name in badge_names))
            is_mod = is_owner or any("moderator" in name or "mod" == name for name in badge_names)
            is_sub = any("member" in name or "sponsor" in name or "subscriber" in name for name in badge_names)
            roles = []
            if is_owner:
                roles.append("owner")
            elif is_mod:
                roles.append("moderator")
            if is_sub:
                roles.append("subscriber")

            message_ex = event.get("messageEx") or []
            if not message_ex:
                message_ex = [event.get("message", "")]
            message = SimpleNamespace(
                id=event.get("id"),
                author=SimpleNamespace(
                    channelId=author_id,
                    name=author_data.get("name") or "Anonymous",
                    imageUrl=author_data.get("photoUrl") or "",
                    isChatOwner=is_owner,
                    isChatModerator=is_mod,
                    isChatSponsor=is_sub,
                ),
                message=event.get("message", ""),
                messageEx=message_ex,
                timestamp=(int(event["timestampUsec"]) // 1000) if event.get("timestampUsec") else None,
            )
            parsed = self._parse_message(message, is_history=is_history)
            if parsed:
                parsed.author.badges = roles
                if renderer_type:
                    parsed.is_event = True
                    parsed.event_type = renderer_type
            return parsed
        except Exception as e:
            logger.error(f"YouTube Chat: ошибка разбора raw pytchat action: {e!r}")
            return None

    @staticmethod
    def _find_raw_message_renderer(action: dict) -> dict | None:
        renderer_keys = (
            "liveChatTextMessageRenderer",
            "liveChatPaidMessageRenderer",
            "liveChatPaidStickerRenderer",
            "liveChatMembershipItemRenderer",
            "liveChatDonationAnnouncementRenderer",
            "liveChatViewerEngagementMessageRenderer",
            "liveChatModeChangeMessageRenderer",
            "liveChatSponsorshipsGiftPurchaseAnnouncementRenderer",
            "liveChatSponsorshipsGiftRedemptionAnnouncementRenderer",
        )
        pending = [action]
        while pending:
            value = pending.pop()
            if isinstance(value, dict):
                for key in renderer_keys:
                    renderer = value.get(key)
                    if isinstance(renderer, dict):
                        return renderer
                pending.extend(value.values())
            elif isinstance(value, list):
                pending.extend(value)
        return None

    @staticmethod
    def _find_raw_event_type(action: dict) -> str:
        renderer_keys = (
            "liveChatPaidMessageRenderer",
            "liveChatPaidStickerRenderer",
            "liveChatMembershipItemRenderer",
            "liveChatDonationAnnouncementRenderer",
            "liveChatSponsorshipsGiftPurchaseAnnouncementRenderer",
            "liveChatSponsorshipsGiftRedemptionAnnouncementRenderer",
        )
        pending = [action]
        while pending:
            value = pending.pop()
            if isinstance(value, dict):
                for key in renderer_keys:
                    if isinstance(value.get(key), dict):
                        return key
                pending.extend(value.values())
            elif isinstance(value, list):
                pending.extend(value)
        return ""

    @staticmethod
    def _renderer_text(value) -> str:
        if isinstance(value, str):
            return value.strip()
        if isinstance(value, dict):
            if value.get("simpleText"):
                return str(value["simpleText"]).strip()
            if value.get("text"):
                return str(value["text"]).strip()
            runs = value.get("runs") or []
            return "".join(str(run.get("text", "")) for run in runs if isinstance(run, dict)).strip()
        return ""

    @classmethod
    def _format_raw_event(cls, renderer: dict | None, event: dict, event_type: str) -> str:
        event_names = {
            "liveChatPaidMessageRenderer": "Суперчат",
            "liveChatPaidStickerRenderer": "Суперстикер",
            "liveChatMembershipItemRenderer": "Участник канала",
            "liveChatDonationAnnouncementRenderer": "Донат",
            "liveChatSponsorshipsGiftPurchaseAnnouncementRenderer": "Подарок участника",
            "liveChatSponsorshipsGiftRedemptionAnnouncementRenderer": "Получена подарочная подписка",
        }
        renderer = renderer or {}
        label = event_names.get(event_type, "Событие YouTube")
        amount = cls._renderer_text(renderer.get("purchaseAmountText"))
        detail = cls._renderer_text(renderer.get("headerSubtext")) or cls._renderer_text(renderer.get("headerPrimaryText"))
        message = cls._renderer_text(renderer.get("message")) or str(event.get("message") or "").strip()
        parts = [label]
        if amount:
            parts.append(amount)
        if detail and detail.casefold() not in label.casefold():
            parts.append(detail)
        if message and message not in parts:
            parts.append(message)
        return ": ".join((parts[0], " — ".join(parts[1:]))) if len(parts) > 1 else parts[0]

    def _emit_reaction_update(self, component: dict) -> None:
        updates = component.get("updates") or []
        latest = None
        for update in updates:
            try:
                event = _parse_raw_action(update)
            except Exception as exc:
                logger.debug(f"YouTube Chat: ошибка разбора pytchat reaction update: {exc!r}")
                continue
            if isinstance(event, dict) and event.get("type") == "emoji_fountain_update":
                latest = event
        if latest is None:
            return

        reaction_counts: dict[str, int] = {}
        for bucket in latest.get("reactionBuckets") or []:
            for reaction in bucket.get("reactionsData") or []:
                emoji = str(reaction.get("unicodeEmojiId") or "").strip()
                try:
                    count = max(0, int(reaction.get("reactionCount", 0)))
                except (TypeError, ValueError):
                    continue
                if emoji and count:
                    reaction_counts[emoji] = reaction_counts.get(emoji, 0) + count
        reactions = [
            {"emoji": emoji, "count": count}
            for emoji, count in reaction_counts.items()
        ]
        from app.core.service_container import container
        bus = container.get("event_bus")
        if bus and self._main_loop and self._main_loop.is_running():
            payload = {
                "platform": self.plugin.instance_id,
                "reactions": reactions,
                "update_time_usec": latest.get("updateTimeUsec"),
            }
            self._main_loop.call_soon_threadsafe(bus.emit, "chat.reactions_updated", payload)

    def _emit_message(self, msg: ChatMessage):
        if not msg or not msg.id:
            return

        broadcaster_name = str(self.plugin.token_data.get("broadcaster_name") or "").strip().casefold()
        is_broadcaster = msg.author.is_owner or (
            broadcaster_name and msg.author.name.strip().casefold() == broadcaster_name
        )
        if is_broadcaster:
            normalized_text = self._normalize_text(msg.text)
            sent_at = self._sent_echoes.get(normalized_text)
            if sent_at is not None and time.monotonic() - sent_at <= 15:
                logger.debug("YouTube Chat: отфильтрован серверный echo собственного сообщения.")
                return

        # 1. Дедупликация по ID
        if msg.id in self._processed_msg_ids:
            return

        # 2. Дедупликация по содержанию (Автор + Текст + 10-секундное окно)
        clean_text = re.sub(r'<img[^>]*>', '', msg.text or '').strip().lower()
        author_key = str(msg.author.id or msg.author.name or '').strip().lower()
        time_window = msg.timestamp // 10000  # 10 секунд
        content_key = f"{author_key}_{clean_text}_{time_window}"

        is_event = bool(getattr(msg, "is_event", False))
        if not is_event and content_key in self._processed_content_keys:
            return

        self._processed_msg_ids[msg.id] = True
        if len(self._processed_msg_ids) > self._max_processed_ids:
            self._processed_msg_ids.popitem(last=False)

        if not is_event:
            self._processed_content_keys[content_key] = True
            if len(self._processed_content_keys) > self._max_processed_ids:
                self._processed_content_keys.popitem(last=False)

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
            payload = msg.to_dict()
            if is_event:
                payload.update({
                    "hide_from_overlay": True,
                })
            bus.emit("chat.message_received", payload)

    def _chat_thread_loop(self, stop_event: threading.Event):
        last_logged_bid = None
        failed_attempts = 0
        first_poll_ever = True

        while not stop_event.is_set():
            broadcast_id = ""
            resolve_retry_delay = 10
            try:
                if self._main_loop and self._main_loop.is_running():
                    future = asyncio.run_coroutine_threadsafe(
                        self._resolve_broadcast_id(), self._main_loop
                    )
                    broadcast_id = future.result(timeout=10)
            except Exception as ex:
                logger.debug(f"YouTube Chat: ошибка _resolve_broadcast_id: {ex!r}")
                if "quota" in str(ex).lower():
                    resolve_retry_delay = 300
                elif "401" in str(ex) or "oauth" in str(ex).lower():
                    resolve_retry_delay = 60

            if not broadcast_id or len(broadcast_id) != 11:
                self._pytchat_active = False
                if failed_attempts == 0 or failed_attempts % 12 == 0:
                    logger.debug(
                        f"YouTube Chat: не удалось определить 11-значный video_id трансляции. "
                        f"Повтор через {resolve_retry_delay}с..."
                    )
                failed_attempts += 1
                stop_event.wait(resolve_retry_delay)
                continue

            if self.plugin.api_client.ended_broadcast_id == broadcast_id:
                stop_event.wait(10)
                continue

            if broadcast_id != last_logged_bid:
                logger.info(f"YouTube Chat: подключение к трансляции ID={broadcast_id}...")
                last_logged_bid = broadcast_id
                failed_attempts = 0

            httpx_client = None
            try:
                # Маршрутизируем pytchat через прокси-сервер (socks5/http) при его наличии
                proxy_url = http_client.get_proxy_settings(self.plugin.instance_id)
                client_kwargs = {
                    "follow_redirects": True,
                    "timeout": httpx.Timeout(15.0, connect=10.0, read=15.0)
                }
                if proxy_url:
                    client_kwargs["proxy"] = proxy_url

                httpx_client = httpx.Client(**client_kwargs)

                processor = getattr(pytchat, "DummyProcessor", _RawPytchatProcessor)
                try:
                    chat = pytchat.create(
                        video_id=broadcast_id,
                        client=httpx_client,
                        processor=processor(),
                        interruptable=False,
                    )
                except TypeError:
                    chat = pytchat.create(
                        video_id=broadcast_id,
                        processor=processor(),
                        interruptable=False,
                    )

                poll_count = 0

                while not stop_event.is_set() and chat.is_alive():
                    selected_id = self.plugin.broadcast_id
                    if (
                        (len(selected_id) == 11 and selected_id != broadcast_id)
                        or self.plugin.api_client.ended_broadcast_id == broadcast_id
                    ):
                        break
                    self._pytchat_active = True
                    data = chat.get()
                    # write raw pytchat object (repr) where possible
                    try:
                        # Attempt to record the pytchat structure (items etc.) as primitives
                        try:
                            raw_log.write_raw("youtube", data, event="pytchat_poll", redact=True)
                        except Exception:
                            raw_log.write_raw("youtube", {"pytchat_obj": repr(data)}, event="pytchat_poll", redact=True)
                    except Exception:
                        pass
                    if data:
                        components = data if isinstance(data, list) else [data]
                        had_chat_data = False
                        for component in components:
                            if not isinstance(component, dict):
                                continue
                            self._emit_reaction_update(component)
                            actions = component.get("chatdata") or []
                            if actions:
                                had_chat_data = True
                            for action in actions:
                                msg = self._parse_raw_message(action, is_history=first_poll_ever)
                                if msg and self._main_loop and self._main_loop.is_running():
                                    self._main_loop.call_soon_threadsafe(self._emit_message, msg)
                        if had_chat_data:
                            first_poll_ever = False

                    poll_count += 1
                    stop_event.wait(0.2)

                self._pytchat_active = False

                if poll_count > 5:
                    failed_attempts = 0
                else:
                    failed_attempts += 1

            except Exception as e:
                self._pytchat_active = False
                failed_attempts += 1
                err_str = str(e)
                if "RECV_PING" in err_str or "CLOSED" in err_str or "LocalProtocolError" in err_str or "RemoteProtocolError" in err_str:
                    logger.debug(f"YouTube Chat: сетевое переподключение pytchat сокета: {e!r}")
                elif failed_attempts == 1:
                    logger.warning(f"YouTube Chat: не удалось подключиться к чату {broadcast_id}: {e!r}")
                elif failed_attempts % 10 == 0:
                    logger.debug(f"YouTube Chat: повторные попытки подключения к {broadcast_id} ({failed_attempts} сбоев)")
            finally:
                self._pytchat_active = False
                if httpx_client is not None:
                    try:
                        httpx_client.close()
                    except Exception:
                        pass

            if stop_event.is_set():
                break

            sleep_time = 15 if failed_attempts > 0 else 5
            stop_event.wait(sleep_time)

    async def _api_chat_poll_loop(self):
        """Резервный опрос чата через официальный YouTube Data API v3 (liveChat/messages)."""
        next_page_token = None
        last_broadcast_id = None

        while self._chat_running:
            try:
                # Если быстрый клиент pytchat работает и получает сообщения,
                # отдыхаем и экономую квоту API v3.
                if self._pytchat_active:
                    await asyncio.sleep(5)
                    continue

                if not self.plugin.token:
                    await asyncio.sleep(10)
                    continue

                broadcast_id = await self._resolve_broadcast_id()
                if not broadcast_id or len(broadcast_id) != 11:
                    await asyncio.sleep(10)
                    continue
                if broadcast_id != last_broadcast_id:
                    next_page_token = None
                    last_broadcast_id = broadcast_id
                if self.plugin.api_client.ended_broadcast_id == broadcast_id:
                    await asyncio.sleep(10)
                    continue

                if (
                    self.plugin.api_client.live_chat_broadcast_id != broadcast_id
                    or not self.plugin.api_client.live_chat_id
                ):
                    await self.plugin.api_client.fetch_chat_history(broadcast_id)

                live_chat_id = self.plugin.api_client.live_chat_id
                if not live_chat_id:
                    await asyncio.sleep(10)
                    continue

                await self.plugin._ensure_token_valid()

                async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=10.0) as client:
                    url = "https://youtube.googleapis.com/youtube/v3/liveChat/messages"
                    params = {
                        "liveChatId": live_chat_id,
                        "part": "id,snippet,authorDetails",
                        "maxResults": 200
                    }
                    if next_page_token:
                        params["pageToken"] = next_page_token

                    resp = await self.plugin.api_client._get(
                        client, "liveChat.messages.list(poll)", url, params=params
                    )
                    if resp.status_code == 200:
                        data = resp.json()
                        # write raw API JSON (best-effort), redact sensitive fields
                        try:
                            raw_log.write_raw("youtube", data, event="api_poll", redact=True)
                        except Exception:
                            pass

                        next_page_token = data.get("nextPageToken")
                        polling_interval = (data.get("pollingIntervalMillis") or 4000) / 1000.0

                        items = data.get("items", [])
                        if items:
                            for item in items:
                                msg = self._parse_api_message(item, is_history=False)
                                if msg:
                                    self._emit_message(msg)

                        await asyncio.sleep(max(3.0, polling_interval))
                    elif resp.status_code == 404:
                        self.plugin.api_client.live_chat_id = None
                        next_page_token = None
                        await asyncio.sleep(10)
                    elif self.plugin.api_client.is_live_chat_ended(resp):
                        self.plugin.api_client.live_chat_id = None
                        self.plugin.api_client.ended_broadcast_id = broadcast_id
                        next_page_token = None
                        await asyncio.sleep(10)
                    elif quota_error(resp):
                        await asyncio.sleep(300)
                    else:
                        await asyncio.sleep(10)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.debug(f"YouTube Chat API v3 polling: {e!r}")
                error_text = str(e).lower()
                if "quota" in error_text:
                    delay = 300
                elif "401" in error_text or "oauth" in error_text or "unauthorized" in error_text:
                    delay = 60
                else:
                    delay = 10
                await asyncio.sleep(delay)
