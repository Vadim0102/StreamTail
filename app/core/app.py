import asyncio
import re
import time
from collections import OrderedDict
from typing import Any
from urllib.parse import urlencode, urlsplit, urlunsplit

from app.core.event_bus import EventBus, EventType
from app.core.plugin_manager import PluginManager
from app.core.scheduler import Scheduler
from app.core.service_container import container
from app.services.chat_service import ChatService
from app.services.donation_service import DonationAlertsService
from app.services.game_service import GameService
from app.services.notification_service import NotificationService
from app.services.stream_service import StreamService
from app.services.tts_service import TTSService
from app.ui.web.api import broadcast_chat_message_to_web, start_web_server, stop_web_server
from app.utils.config import load_config, save_config
from app.utils.text_utils import is_chat_command
from app.utils.http_client import close_shared_client
from app.utils.logger import logger
from app.utils import db


class StreamTailApp:
    def __init__(self) -> None:
        self._is_shutdown = False
        # Сильные ссылки на фоновые задачи: event loop хранит их слабо, и GC мог убить задачу на await
        self._background_tasks: set[asyncio.Task] = set()
        self.start_time_ms = int(time.time() * 1000)
        self._web_enabled = False

        self.config = load_config()
        self.event_bus = EventBus()
        self.plugin_manager = PluginManager(self.config)

        self.stream_service = StreamService(self.plugin_manager)
        self.game_service = GameService(self.config, self.plugin_manager)
        self.notification_service = NotificationService(self.event_bus)
        self.tts_service = TTSService(self.config, self.event_bus)
        self.chat_service = ChatService(self.plugin_manager, self.event_bus, self.config)
        self.donation_service = DonationAlertsService(self.event_bus)
        self.tts_service.donations_config = self.config.get("donations", {})
        self._user_profile_cache: OrderedDict[tuple[str, str], dict[str, Any] | None] = OrderedDict()
        self.platform_status: dict[str, dict[str, Any]] = {}
        self.gui: Any | None = None

        self._register_services()

        self.scheduler = Scheduler(self.event_bus, self.plugin_manager)

    def _spawn(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        return task

    def _register_services(self) -> None:
        container.register("event_bus", self.event_bus)
        container.register("stream", self.stream_service)
        container.register("games", self.game_service)
        container.register("config", self.config)
        container.register("tts", self.tts_service)
        container.register("chat", self.chat_service)

    async def start_background(self, start_web: bool = True) -> None:
        self._web_enabled = start_web
        logger.info("Инициализация сервисов и загрузка плагинов...")

        if start_web:
            from app.ui.web import server as web_server
            start_web_server(self)
            await web_server.wait_for_web_server_start()
            self._log_dashboard_links()

        self.plugin_manager.load_plugins()
        self.tts_service.start()

        self._setup_event_subscriptions()
        await self.donation_service.configure(self.config.get("donations", {}))

        for plugin in self.plugin_manager.all().values():
            if plugin.enabled and hasattr(plugin, "start_chat_listener"):
                self._spawn(plugin.start_chat_listener())

        self.event_bus.emit(EventType.PLUGINS_LOADED, {"plugins": list(self.plugin_manager.all().keys())})
        self.scheduler.start(interval=self.config.get("app", {}).get("check_interval", 15))
        logger.info("Фоновая инициализация завершена.")

    def _log_dashboard_links(self) -> None:
        app_config = self.config.get("app", {}) or {}
        remote_url = str(
            app_config.get("remote_overlay_url") or "https://vadim0102.github.io/StreamTail/overlay.html"
        ).strip()
        if not remote_url.startswith(("http://", "https://")):
            remote_url = f"https://{remote_url}"

        try:
            remote = urlsplit(remote_url)
            if remote.scheme not in {"http", "https"} or not remote.netloc:
                raise ValueError("ожидался полный http(s) URL")
            page_directory = remote.path.rsplit("/", 1)[0] + "/"
            overlay_path = page_directory + "overlay.html"
            dashboard_path = page_directory + "dashboard.html"
            # Не переносим учетные данные URL и токен доступа в логи.
            public_host = remote.netloc.rsplit("@", 1)[-1]
            public_query = urlencode({"ws": "ws://127.0.0.1:8000/api/chat/ws"})
            overlay_url = urlunsplit((remote.scheme, public_host, overlay_path, public_query, ""))
            dashboard_url = urlunsplit((remote.scheme, public_host, dashboard_path, public_query, ""))
        except ValueError as exc:
            logger.warning(f"Не удалось сформировать ссылку на публичный дашборд: {exc}")
            overlay_url = "https://vadim0102.github.io/StreamTail/overlay.html"
            dashboard_url = "https://vadim0102.github.io/StreamTail/dashboard.html"

        access_note = (
            "|  Ключи доступа: веб-панель -> Настройки -> Доступ к веб-панели.\n"
            if str(app_config.get("overlay_token") or "").strip()
            else ""
        )
        logger.info(
            "\n"
            "+----------------------------------------------------------------------+\n"
            "|                    S T R E A M T A I L                               |\n"
            "|                    D A S H B O A R D                                 |\n"
            "+----------------------------------------------------------------------+\n"
            "|  ЛОКАЛЬНАЯ ПАНЕЛЬ:  http://127.0.0.1:8000/                           |\n"
            f"|  ПУБЛИЧНЫЙ OBS-ОВЕРЛЕЙ: {overlay_url}\n"
            f"|  ПУБЛИЧНЫЙ ДАШБОРД: {dashboard_url}\n"
            f"{access_note}"
            "+----------------------------------------------------------------------+"
        )

    def _setup_event_subscriptions(self) -> None:
        self.event_bus.subscribe(EventType.STREAM_STATUS_CHECKED, self._cache_platform_status)

        def _should_send_to_overlay(data: dict[str, Any]) -> bool:
            if not data or not isinstance(data, dict) or data.get("is_history"):
                return False
            msg_ts = data.get("timestamp", 0)
            # Допуск рассинхронизации часов до 30 секунд
            return not (msg_ts and msg_ts < (self.start_time_ms - 30000))

        self.event_bus.subscribe(
            EventType.CHAT_MESSAGE_RECEIVED,
            lambda d: self._spawn(self._broadcast_chat_message(d)) if _should_send_to_overlay(d) else None,
        )
        self.event_bus.subscribe(
            EventType.CHAT_MESSAGE_ID_UPDATED,
            lambda d: self._spawn(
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
            lambda d: self._spawn(
                broadcast_chat_message_to_web({
                    "action": "delete",
                    "platform": d["platform"],
                    "msg_id": d["msg_id"],
                })
            ),
        )
        self.event_bus.subscribe(
            EventType.CHAT_USER_BANNED,
            lambda d: self._spawn(
                broadcast_chat_message_to_web({
                    "action": "ban_user",
                    "platform": d["platform"],
                    "username": d["username"],
                })
            ),
        )
        self.event_bus.subscribe(
            EventType.CHAT_REACTIONS_UPDATED,
            lambda d: self._spawn(broadcast_chat_message_to_web({
                "action": "reaction_update",
                "platform": d.get("platform", ""),
                "reactions": d.get("reactions", []),
            })) if self._web_enabled else None,
        )

    def _cache_platform_status(self, data: dict[str, Any]) -> None:
        platform = data.get("platform")
        if platform:
            self.platform_status[platform] = dict(data)

    async def _broadcast_chat_message(self, data: dict[str, Any]) -> None:
        if not self._web_enabled:
            return
        platform = str(data.get("platform", "")).lower()
        plugin = self.plugin_manager.get(platform)
        platform_config = self.config.get("platforms", {}).get(platform, {}) or {}
        overlay_config = self.config.get("overlay", {}) or {}
        command_prefixes = overlay_config.get(
            "command_prefixes",
            self.config.get("tts", {}).get("command_prefixes", "!./?$#"),
        )
        message_text = str(data.get("text", ""))
        is_command = is_chat_command(message_text, command_prefixes)
        is_tenor_command = self.chat_service.tenor_service.command_id(message_text) is not None
        tenor_media = None
        try:
            tenor_media = await self.chat_service.resolve_tenor_message(message_text)
        except Exception as exc:
            logger.warning(f"Не удалось разрешить GIF Tenor для веб-чата: {exc!r}")
        channel = ""
        if plugin:
            channel = (
                getattr(plugin, "channel_slug", "")
                or getattr(plugin, "owner_id", "")
                or platform_config.get("channel_id", "")
                or platform_config.get("channel", "")
                or getattr(plugin, "broadcast_id", "")
                or platform_config.get("broadcast_id", "")
            )
        payload = {
            **data,
            "channel": str(channel or "").strip(),
            "channel_label": str(platform_config.get("display_name") or "").strip(),
            "shadowed": self.chat_service.is_shadowed_user(
                platform,
                str((data.get("author") or {}).get("id") or ""),
                str((data.get("author") or {}).get("name") or ""),
            ),
            "hide_from_overlay": bool(data.get("hide_from_overlay")) or bool(
                overlay_config.get("hide_commands", False) and is_command and not is_tenor_command
            ),
        }
        payload["hide_from_overlay"] = payload["hide_from_overlay"] or payload["shadowed"]
        if tenor_media:
            payload["tenor_media"] = tenor_media
        author = dict(payload.get("author") or {})
        author_id = str(author.get("id") or "")
        if author_id:
            identity_platform = "donationalerts" if platform == "donationalerts" else platform.split("__", 1)[0]
            identity_key = (identity_platform, author_id)
            if identity_key in self._user_profile_cache:
                user_profile = self._user_profile_cache[identity_key]
                self._user_profile_cache.move_to_end(identity_key)
            else:
                user_profile = await asyncio.to_thread(
                    db.db_manager.find_user_by_identity,
                    identity_platform,
                    author_id,
                )
                self._user_profile_cache[identity_key] = user_profile
                if len(self._user_profile_cache) > 5000:
                    self._user_profile_cache.popitem(last=False)
            if user_profile:
                author["name"] = user_profile["display_name"] or author.get("name", "")
                author["profile_role"] = user_profile["role"]
                payload["user_color"] = user_profile["color"]
                payload["author"] = author
        configured_color = str(
            platform_config.get("brand_color") or platform_config.get("color") or ""
        ).strip()
        plugin_color = configured_color or (getattr(plugin, "brand_color", "") if plugin else "")
        if plugin_color and re.fullmatch(r"#[0-9a-fA-F]{6}", str(plugin_color)):
            payload["platform_color"] = plugin_color
        configured_name = str(platform_config.get("display_name") or "").strip()
        if configured_name:
            payload["platform_name"] = configured_name
        elif plugin and getattr(plugin, "display_name", None):
            payload["platform_name"] = plugin.display_name
        await broadcast_chat_message_to_web(payload)

    def update_app_config(self, new_config: dict[str, Any]) -> None:
        if new_config is not self.config:
            self.config.clear()
            self.config.update(new_config)

        save_config(self.config)
        self.tts_service.config = self.config.get("tts", {})
        self.tts_service.donations_config = self.config.get("donations", {})
        self._spawn(self.donation_service.configure(self.config.get("donations", {})))
        existing_plugins = set(self.plugin_manager.all())
        self.plugin_manager.load_plugins()
        platform_config = self.config.get("platforms", {})
        removed_plugins = set(self.plugin_manager.all()) - set(platform_config)
        for name in removed_plugins:
            plugin = self.plugin_manager.all().pop(name)
            plugin.disable()
            self.platform_status.pop(name, None)
            if hasattr(plugin, "stop_chat_listener"):
                self._spawn(plugin.stop_chat_listener())

        for name, plugin in self.plugin_manager.all().items():
            plugin_cfg = platform_config.get(name, {})
            plugin.config = plugin_cfg
            was_enabled = plugin.enabled
            should_be_enabled = plugin_cfg.get("enabled", name in platform_config)

            if should_be_enabled:
                plugin.enable()
                if (name not in existing_plugins or not was_enabled) and hasattr(plugin, "start_chat_listener"):
                    self._spawn(plugin.start_chat_listener())
            else:
                plugin.disable()
                if was_enabled and hasattr(plugin, "stop_chat_listener"):
                    self._spawn(plugin.stop_chat_listener())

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
        await self.donation_service.shutdown()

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
            loop = None
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                try:
                    loop = asyncio.get_event_loop_policy().get_event_loop()
                except Exception:
                    pass

            if loop and loop.is_running():
                for name, plugin in self.plugin_manager.all().items():
                    if hasattr(plugin, "stop_chat_listener"):
                        loop.create_task(plugin.stop_chat_listener())
        except Exception:
            pass
