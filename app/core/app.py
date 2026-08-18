import asyncio
import time
from typing import Any

from app.core.event_bus import EventBus, EventType
from app.core.plugin_manager import PluginManager
from app.core.scheduler import Scheduler
from app.core.service_container import container
from app.services.chat_service import ChatService
from app.services.game_service import GameService
from app.services.notification_service import NotificationService
from app.services.stream_service import StreamService
from app.services.tts_service import TTSService
from app.ui.desktop.main_window import StreamTailGUI
from app.ui.web.api import broadcast_chat_message_to_web, start_web_server, stop_web_server
from app.utils.config import load_config, save_config
from app.utils.http_client import close_shared_client
from app.utils.logger import logger


class StreamTailApp:
    def __init__(self) -> None:
        self._is_shutdown = False
        self.start_time_ms = int(time.time() * 1000)

        self.config = load_config()
        self.event_bus = EventBus()
        self.plugin_manager = PluginManager(self.config)

        self.stream_service = StreamService(self.plugin_manager)
        self.game_service = GameService(self.config, self.plugin_manager)
        self.notification_service = NotificationService(self.event_bus)
        self.tts_service = TTSService(self.config, self.event_bus)
        self.chat_service = ChatService(self.plugin_manager, self.event_bus)

        self._register_services()

        self.scheduler = Scheduler(self.event_bus, self.plugin_manager)
        self.gui = StreamTailGUI(self)

    def _register_services(self) -> None:
        container.register("event_bus", self.event_bus)
        container.register("stream", self.stream_service)
        container.register("games", self.game_service)
        container.register("config", self.config)
        container.register("tts", self.tts_service)
        container.register("chat", self.chat_service)

    async def start_background(self) -> None:
        logger.info("Инициализация сервисов и загрузка плагинов...")
        self.plugin_manager.load_plugins()

        start_web_server(self)
        self.tts_service.start()

        self._setup_event_subscriptions()

        platform_config = self.config.get("platforms", {})
        for name, plugin in self.plugin_manager.all().items():
            if platform_config.get(name.lower(), {}).get("enabled", True):
                plugin.enable()
                if hasattr(plugin, "start_chat_listener"):
                    asyncio.create_task(plugin.start_chat_listener())

        self.event_bus.emit(EventType.PLUGINS_LOADED, {"plugins": list(self.plugin_manager.all().keys())})
        self.scheduler.start(interval=self.config.get("app", {}).get("check_interval", 15))
        logger.info("Фоновая инициализация завершена.")

    def _setup_event_subscriptions(self) -> None:
        def _should_send_to_overlay(data: dict[str, Any]) -> bool:
            if not data or not isinstance(data, dict) or data.get("is_history"):
                return False
            msg_ts = data.get("timestamp", 0)
            # Допуск рассинхронизации часов до 30 секунд
            return not (msg_ts and msg_ts < (self.start_time_ms - 30000))

        self.event_bus.subscribe(
            EventType.CHAT_MESSAGE_RECEIVED,
            lambda d: asyncio.create_task(broadcast_chat_message_to_web(d)) if _should_send_to_overlay(d) else None,
        )
        self.event_bus.subscribe(
            EventType.CHAT_MESSAGE_ID_UPDATED,
            lambda d: asyncio.create_task(
                broadcast_chat_message_to_web({
                    "action": "update_id",
                    "platform": d["platform"],
                    "old_id": d["old_id"],
                    "new_id": d["new_id"],
                })
            ),
        )
        self.event_bus.subscribe(
            EventType.CHAT_MESSAGE_DELETED,
            lambda d: asyncio.create_task(
                broadcast_chat_message_to_web({
                    "action": "delete",
                    "platform": d["platform"],
                    "msg_id": d["msg_id"],
                })
            ),
        )
        self.event_bus.subscribe(
            EventType.CHAT_USER_BANNED,
            lambda d: asyncio.create_task(
                broadcast_chat_message_to_web({
                    "action": "ban_user",
                    "platform": d["platform"],
                    "username": d["username"],
                })
            ),
        )

    def update_app_config(self, new_config: dict[str, Any]) -> None:
        if new_config is not self.config:
            self.config.clear()
            self.config.update(new_config)

        save_config(self.config)
        platform_config = self.config.get("platforms", {})

        for name, plugin in self.plugin_manager.all().items():
            plugin_cfg = platform_config.get(name.lower(), {})
            plugin.config = plugin_cfg
            was_enabled = plugin.enabled
            should_be_enabled = plugin_cfg.get("enabled", True)

            if should_be_enabled:
                plugin.enable()
                if not was_enabled and hasattr(plugin, "start_chat_listener"):
                    asyncio.create_task(plugin.start_chat_listener())
            else:
                plugin.disable()
                if was_enabled and hasattr(plugin, "stop_chat_listener"):
                    asyncio.create_task(plugin.stop_chat_listener())

    async def restart_platform_chat(self, platform_name: str) -> None:
        plugin = self.plugin_manager.get(platform_name)
        if plugin:
            if hasattr(plugin, "stop_chat_listener"):
                await plugin.stop_chat_listener()
            if plugin.enabled and hasattr(plugin, "start_chat_listener"):
                await plugin.start_chat_listener()

    async def restart_all_chats(self) -> None:
        stop_tasks = [
            plugin.stop_chat_listener()
            for plugin in self.plugin_manager.all().values()
            if hasattr(plugin, "stop_chat_listener")
        ]
        if stop_tasks:
            await asyncio.gather(*stop_tasks, return_exceptions=True)

        start_tasks = [
            plugin.start_chat_listener()
            for plugin in self.plugin_manager.all().values()
            if plugin.enabled and hasattr(plugin, "start_chat_listener")
        ]
        if start_tasks:
            await asyncio.gather(*start_tasks, return_exceptions=True)

    async def shutdown_async(self) -> None:
        if self._is_shutdown:
            return
        self._is_shutdown = True

        logger.info("Остановка StreamTail (Graceful Shutdown)...")
        self.scheduler.stop()
        self.tts_service.stop()

        try:
            await stop_web_server()
        except Exception as e:
            logger.debug(f"Ошибка при остановке веб-сервера: {e!r}")

        stop_tasks = [
            plugin.stop_chat_listener()
            for plugin in self.plugin_manager.all().values()
            if hasattr(plugin, "stop_chat_listener")
        ]
        if stop_tasks:
            await asyncio.gather(*stop_tasks, return_exceptions=True)

        try:
            await close_shared_client()
        except Exception as e:
            logger.debug(f"Ошибка при закрытии HTTP-соединений: {e!r}")

    def shutdown(self) -> None:
        if self._is_shutdown:
            return
        self._is_shutdown = True

        self.scheduler.stop()
        self.tts_service.stop()

        try:
            loop = asyncio.get_event_loop()
            if loop and loop.is_running():
                for name, plugin in self.plugin_manager.all().items():
                    if hasattr(plugin, "stop_chat_listener"):
                        loop.create_task(plugin.stop_chat_listener())
        except Exception:
            pass
