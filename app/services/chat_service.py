import asyncio
import copy
import time
from concurrent.futures import ThreadPoolExecutor
import traceback
import json
import re
from pathlib import Path
from collections import OrderedDict
from typing import Any

from app.core.event_bus import EventBus, EventType
from app.core.plugin_manager import PluginManager
from app.core.schemas import ChatAuthor, ChatMessage
from app.services.tenor_service import TenorService
from app.utils.logger import logger
from app.utils.paths import get_app_data_dir


CHAT_FEATURE_COMMANDS = {
    "foxviewer_gifs": re.compile(r"/tenor\s+\d+", re.IGNORECASE),
}


def is_shadowed_identity(
    platform: str,
    user_id: str | None,
    username: str | None,
    shadowed_users: list[dict[str, Any]],
) -> bool:
    platform_type = str(platform or "").lower().split("__", 1)[0]
    normalized_name = str(username or "").strip().lstrip("@").casefold()
    normalized_id = str(user_id or "").strip()
    for entry in shadowed_users:
        if not isinstance(entry, dict) or str(entry.get("platform", "")).lower() != platform_type:
            continue
        entry_id = str(entry.get("user_id") or "").strip()
        entry_name = str(entry.get("username") or "").strip().lstrip("@").casefold()
        if normalized_id and entry_id:
            if normalized_id == entry_id:
                return True
        elif normalized_name and entry_name and normalized_name == entry_name:
            return True
    return False


class ChatService:
    def __init__(self, plugin_manager: PluginManager, event_bus: EventBus, config: dict[str, Any]) -> None:
        self.plugin_manager = plugin_manager
        self.event_bus = event_bus
        self.config = config
        self.tenor_service = TenorService()
        self._seen_ids: OrderedDict[str, bool] = OrderedDict()
        self._max_cache_size = 1000
        # Один поток для записи лога: порядок строк сохраняется, event loop не блокируется диском
        self._raw_log_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="chat-raw-log")

        self.event_bus.subscribe(EventType.CHAT_MESSAGE_RECEIVED, self._on_message_received)

        # Initialize raw chat log file (writes JSON lines). Exclude sensitive fields when possible.
        try:
            logs_dir = get_app_data_dir() / "logs"
            logs_dir.mkdir(parents=True, exist_ok=True)
            import time
            run_id = time.strftime("%Y%m%d_%H%M%S")
            # This file contains the parsed/chat message view (ndjson per message)
            self._raw_chat_log_path = logs_dir / f"chat_parsed_{run_id}.ndjson"
            # Ротация: старые chat_parsed_*.ndjson (старше 7 дней) раньше копились бесконечно
            cutoff = time.time() - 7 * 24 * 3600
            for old in logs_dir.glob("chat_parsed_*.ndjson"):
                try:
                    if old != self._raw_chat_log_path and old.stat().st_mtime < cutoff:
                        old.unlink()
                except OSError:
                    pass
        except Exception as e:
            logger.error(f"ChatService: не удалось инициализировать путь для raw лога чата: {e!r}")
            self._raw_chat_log_path = None

    def is_shadowed_user(self, platform: str, user_id: str | None, username: str | None) -> bool:
        overlay = self.config.get("overlay", {}) or {}
        if not isinstance(overlay, dict):
            return False
        shadowed_users = overlay.get("shadowed_users", [])
        if not isinstance(shadowed_users, list):
            return False
        return is_shadowed_identity(platform, user_id, username, shadowed_users)

    def set_shadowed_user(
        self,
        platform: str,
        user_id: str | None,
        username: str | None,
        shadowed: bool,
    ) -> bool:
        if not isinstance(platform, str) or not isinstance(shadowed, bool):
            raise ValueError("Некорректные данные теневого пользователя.")
        platform_type = platform.lower().split("__", 1)[0].strip()
        if not re.fullmatch(r"[a-z0-9_-]{1,64}", platform_type):
            raise ValueError("Некорректное имя платформы.")
        if user_id is not None and not isinstance(user_id, str):
            raise ValueError("ID пользователя должен быть строкой.")
        if username is not None and not isinstance(username, str):
            raise ValueError("Имя пользователя должно быть строкой.")
        normalized_id = (user_id or "").strip()
        normalized_name = (username or "").strip().lstrip("@")
        if len(normalized_id) > 256 or len(normalized_name) > 128:
            raise ValueError("ID или имя пользователя слишком длинное.")
        if not normalized_id and not normalized_name:
            raise ValueError("У пользователя должен быть ID или имя.")

        overlay = self.config.get("overlay")
        if not isinstance(overlay, dict):
            overlay = {}
            self.config["overlay"] = overlay
        had_shadowed_users = "shadowed_users" in overlay
        original_entries = overlay.get("shadowed_users")
        entries = overlay.get("shadowed_users", [])
        if not isinstance(entries, list):
            entries = []

        def matches(entry: Any) -> bool:
            if not isinstance(entry, dict) or str(entry.get("platform", "")).lower() != platform_type:
                return False
            entry_id = str(entry.get("user_id") or "").strip()
            entry_name = str(entry.get("username") or "").strip().lstrip("@")
            if normalized_id and entry_id:
                return normalized_id == entry_id
            return bool(normalized_name and entry_name and normalized_name.casefold() == entry_name.casefold())

        matching = [entry for entry in entries if matches(entry)]
        if shadowed and matching:
            current = matching[0]
            if not normalized_name:
                normalized_name = str(current.get("username") or "").strip().lstrip("@")
            if (
                str(current.get("user_id") or "").strip() == normalized_id
                and str(current.get("username") or "").strip().lstrip("@").casefold() == normalized_name.casefold()
            ):
                return False
            entries = [entry for entry in entries if not matches(entry)]
        elif not shadowed and not matching:
            return False
        else:
            entries = [entry for entry in entries if not matches(entry)]

        if shadowed:
            if len(entries) >= 5000:
                raise ValueError("Список теневых пользователей достиг лимита в 5000 записей.")
            entries.append({
                "platform": platform_type,
                "user_id": normalized_id,
                "username": normalized_name,
            })

        overlay["shadowed_users"] = entries
        from app.utils import profile_manager
        try:
            profile_manager.save_current_profile_config(self.config)
        except Exception:
            if had_shadowed_users:
                overlay["shadowed_users"] = original_entries
            else:
                overlay.pop("shadowed_users", None)
            raise
        return True

    async def resolve_tenor_message(self, text: str) -> dict[str, Any] | None:
        features = self.config.get("chat_features", {}) or {}
        if not features.get("foxviewer_gifs", True):
            return None
        gif_id = self.tenor_service.command_id(text)
        if not gif_id:
            return None
        return await self.tenor_service.resolve(gif_id)

    def _sanitize_for_log(self, obj):
        """Recursively sanitize a data structure by redacting sensitive keys.
        Known sensitive key substrings: token, secret, key, cookie, auth, session, password, perm_key, stream_key, access_token, refresh_token, email
        """
        sensitive_subs = ("token", "secret", "key", "cookie", "auth", "session", "password", "perm_key", "stream_key", "access_token", "refresh_token", "email")
        if isinstance(obj, dict):
            out = {}
            for k, v in obj.items():
                kl = str(k).lower()
                if any(sub in kl for sub in sensitive_subs):
                    out[k] = "<REDACTED>"
                else:
                    out[k] = self._sanitize_for_log(v)
            return out
        elif isinstance(obj, list):
            return [self._sanitize_for_log(x) for x in obj]
        else:
            # primitive
            return obj

    def _write_raw_chat(self, data: dict[str, Any]) -> None:
        """Write a JSON line to raw chat log with minimal sanitization. Non-blocking best-effort.
        """
        if not getattr(self, "_raw_chat_log_path", None):
            return
        try:
            safe = self._sanitize_for_log(data)
            # annotate as history if present
            is_hist = bool(safe.get("is_history"))
            line = {
                "ts": int(time.time() * 1000),
                "is_history": is_hist,
                "data": safe
            }
            with open(self._raw_chat_log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(line, ensure_ascii=False) + "\n")
        except Exception as e:
            logger.debug(f"ChatService: не удалось записать raw лог чата: {e!r}")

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
        # write raw data (best-effort), before any processing
        try:
            if getattr(self, "_raw_chat_log_path", None):
                asyncio.get_running_loop().run_in_executor(
                    self._raw_log_executor, self._write_raw_chat, copy.deepcopy(data)
                )
        except Exception:
            pass

        msg_id = data.get("id")
        message_key = f"{data.get('platform', '')}:{msg_id}"
        if msg_id and self.is_duplicate(message_key):
            return

        text = data.get("text", "")
        if text.startswith("!"):
            asyncio.create_task(self._handle_chat_command(data))

    def _is_chat_feature_disabled(self, text: str) -> bool:
        features = self.config.get("chat_features", {}) or {}
        normalized_text = text.strip()
        for feature, command_pattern in CHAT_FEATURE_COMMANDS.items():
            if command_pattern.fullmatch(normalized_text) and not features.get(feature, True):
                logger.info(f"ChatService: команда функции '{feature}' отключена в настройках.")
                return True
        return False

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
        if self._is_chat_feature_disabled(text):
            return False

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
        if self._is_chat_feature_disabled(text):
            return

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
            plugin = self.plugin_manager.get(platform)
            if not plugin or not plugin.local_chat_echo_required:
                return

            msg_id = f"echo_{platform}_{int(time.time() * 1000)}"
            if hasattr(plugin, "register_sent_echo"):
                plugin.register_sent_echo(msg_id, text)

            author_name = "Вы"

            login_fetcher = getattr(plugin, "_fetch_auth_user_login", None)
            if not callable(login_fetcher):
                login_fetcher = getattr(plugin, "_fetch_user_login", None)
            if callable(login_fetcher):
                try:
                    login = await login_fetcher()
                    if login:
                        author_name = login.lstrip("@")
                except Exception as ex:
                    logger.debug(f"ChatService: Не удалось определить login для локального эха: {ex!r}")

            channel_slug = str(getattr(plugin, "channel_slug", "") or "").lower()
            is_owner = not channel_slug or author_name.lower() == channel_slug
            echo_msg = ChatMessage(
                id=msg_id,
                platform=platform,
                author=ChatAuthor(
                    id="local_broadcaster",
                    name=author_name,
                    is_owner=is_owner,
                    is_mod=True,
                    badges=["owner", "moderator"] if is_owner else ["moderator"],
                ),
                text=text,
                timestamp=int(time.time() * 1000),
            )

            self.event_bus.emit(EventType.CHAT_MESSAGE_RECEIVED, echo_msg.to_dict())

        except Exception as e:
            logger.error(f"ChatService: Ошибка локального эха: {e!r}\n{traceback.format_exc()}")
