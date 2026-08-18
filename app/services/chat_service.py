import asyncio
import time
import traceback
from collections import OrderedDict
from typing import Any

from app.core.event_bus import EventBus, EventType
from app.core.plugin_manager import PluginManager
from app.core.schemas import ChatAuthor, ChatMessage
from app.utils.logger import logger


class ChatService:
    def __init__(self, plugin_manager: PluginManager, event_bus: EventBus) -> None:
        self.plugin_manager = plugin_manager
        self.event_bus = event_bus
        self._seen_ids: OrderedDict[str, bool] = OrderedDict()
        self._max_cache_size = 1000

        self.event_bus.subscribe(EventType.CHAT_MESSAGE_RECEIVED, self._on_message_received)

    def is_duplicate(self, msg_id: str) -> bool:
        if not msg_id:
            return False
        if msg_id in self._seen_ids:
            return True

        self._seen_ids[msg_id] = True
        if len(self._seen_ids) > self._max_cache_size:
            self._seen_ids.popitem(last=False)
        return False

    async def _on_message_received(self, data: dict[str, Any]) -> None:
        msg_id = data.get("id")
        if msg_id and self.is_duplicate(msg_id):
            return

        text = data.get("text", "")
        if text.startswith("!"):
            asyncio.create_task(self._handle_chat_command(data))

    async def _handle_chat_command(self, data: dict[str, Any]) -> None:
        text = data.get("text", "")
        platform = data.get("platform")
        author_name = data.get("author", {}).get("name", "User")

        parts = text.split(" ", 1)
        cmd = parts[0].lower()

        # if cmd == "!ping" and platform:
        #     reply = f"@{author_name}, Pong! StreamTail работает исправно."
        #     await self.send_message(platform, reply)

    async def send_message(self, platform: str, text: str, reply_parent_id: str | None = None) -> bool:
        plugin = self.plugin_manager.get(platform)
        if not plugin or not plugin.enabled:
            logger.warning(f"ChatService: Платформа '{platform}' не найдена или отключена.")
            return False

        logger.debug(f"ChatService: Отправка на '{platform}': '{text}' (reply_to={reply_parent_id})")
        try:
            success = await plugin.send_chat_message(text, reply_parent_msg_id=reply_parent_id)
            if success:
                logger.info(f"ChatService: Сообщение успешно отправлено на '{platform}'")
                await self._echo_locally(platform, text)
                return True

            logger.warning(f"ChatService: Платформа '{platform}' отклонила отправку сообщения.")
            return False
        except Exception as e:
            logger.error(f"ChatService: Исключение при отправке на '{platform}': {e!r}")
            return False

    async def send_global_message(self, text: str) -> None:
        """Массовая отправка сообщения во все подключенные активные чаты."""
        logger.debug(f"ChatService: Массовая рассылка во все активные чаты: '{text}'")
        tasks = []

        for name, plugin in self.plugin_manager.all().items():
            if plugin.enabled:

                async def _send_single(p_name=name, p_plugin=plugin):
                    try:
                        if await p_plugin.send_chat_message(text):
                            await self._echo_locally(p_name.lower(), text)
                        else:
                            logger.warning(f"ChatService: Платформа '{p_name}' отклонила массовое сообщение.")
                    except Exception as ex:
                        logger.error(f"ChatService: Ошибка отправки массового сообщения на {p_name}: {ex!r}")

                tasks.append(_send_single())

        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def pin_message(self, platform: str, message_id: str, duration: int | None = None) -> bool:
        plugin = self.plugin_manager.get(platform)
        if plugin and plugin.enabled:
            return await plugin.pin_chat_message(message_id, duration)
        return False

    async def delete_message(self, platform: str, message_id: str) -> bool:
        plugin = self.plugin_manager.get(platform)
        if plugin and plugin.enabled:
            return await plugin.delete_chat_message(message_id)
        return False

    async def ban_user(
        self, platform: str, user_id: str, reason: str = "", duration: int | None = None
    ) -> bool:
        plugin = self.plugin_manager.get(platform)
        if plugin and plugin.enabled:
            return await plugin.ban_chat_user(user_id, reason, duration)
        return False

    async def _echo_locally(self, platform: str, text: str) -> None:
        try:
            platform = platform.lower()
            author_name = "Вы"
            plugin = self.plugin_manager.get(platform)

            if plugin and hasattr(plugin, "_fetch_user_login"):
                try:
                    login = await plugin._fetch_user_login()
                    if login:
                        author_name = login.lstrip("@")
                except Exception as ex:
                    logger.debug(f"ChatService: Не удалось определить login для локального эха: {ex!r}")

            msg_id = f"echo_{platform}_{int(time.time() * 1000)}"
            echo_msg = ChatMessage(
                id=msg_id,
                platform=platform,
                author=ChatAuthor(
                    id="local_broadcaster",
                    name=author_name,
                    is_owner=True,
                    is_mod=True,
                    badges=["owner"],
                ),
                text=text,
                timestamp=int(time.time() * 1000),
            )

            self.event_bus.emit(EventType.CHAT_MESSAGE_RECEIVED, echo_msg.to_dict())

            if plugin and hasattr(plugin, "register_sent_echo"):
                plugin.register_sent_echo(msg_id)

        except Exception as e:
            logger.error(f"ChatService: Ошибка локального эха: {e!r}\n{traceback.format_exc()}")
