import asyncio
import inspect
from collections.abc import Callable
from enum import Enum
from typing import Any

from app.utils.logger import logger


class EventType(str, Enum):
    CHAT_MESSAGE_RECEIVED = "chat.message_received"
    CHAT_MESSAGE_DELETED = "chat.message_deleted"
    CHAT_MESSAGE_ID_UPDATED = "chat.message_id_updated"
    CHAT_USER_BANNED = "chat.user_banned"
    CHAT_REACTIONS_UPDATED = "chat.reactions_updated"
    CHAT_HISTORY_LOADED = "chat.history_loaded"
    STREAM_STATUS_CHECKED = "stream.status_checked"
    PLUGINS_LOADED = "plugins.loaded"


class EventBus:
    def __init__(self) -> None:
        self._listeners: dict[str, list[Callable[..., Any]]] = {}
        self._background_tasks: set[asyncio.Task[Any]] = set()

    def subscribe(self, event_pattern: str | EventType, callback: Callable[..., Any]) -> None:
        pattern = event_pattern.value if isinstance(event_pattern, EventType) else event_pattern
        self._listeners.setdefault(pattern, []).append(callback)

    def unsubscribe(self, event_pattern: str | EventType, callback: Callable[..., Any]) -> None:
        pattern = event_pattern.value if isinstance(event_pattern, EventType) else event_pattern
        if pattern in self._listeners:
            self._listeners[pattern] = [cb for cb in self._listeners[pattern] if cb != callback]

    def emit(self, event_name: str | EventType, data: dict[str, Any] | None = None) -> None:
        name = event_name.value if isinstance(event_name, EventType) else event_name
        event_data = data or {}

        for pattern, callbacks in list(self._listeners.items()):
            if pattern == name or (pattern.endswith("*") and name.startswith(pattern[:-1])):
                for callback in callbacks:
                    self._invoke_callback(name, callback, event_data)

    def _invoke_callback(self, event_name: str, callback: Callable[..., Any], data: dict[str, Any]) -> None:
        try:
            if inspect.iscoroutinefunction(callback):
                try:
                    loop = asyncio.get_running_loop()
                    task = loop.create_task(callback(data))
                    self._background_tasks.add(task)
                    cb_name = getattr(callback, "__qualname__", str(callback))
                    # Фиксируем параметры через аргументы по умолчанию в лямбде
                    task.add_done_callback(
                        lambda t, en=event_name, cn=cb_name: self._on_task_completed(t, en, cn)
                    )
                except RuntimeError:
                    logger.warning(f"EventBus: отсутствует active loop для асинхронного события '{event_name}'")
            else:
                callback(data)
        except Exception as e:
            cb_name = getattr(callback, "__qualname__", str(callback))
            logger.error(f"EventBus: Исключение в обработчике '{event_name}' ({cb_name}): {e!r}")

    def _on_task_completed(self, task: asyncio.Task[Any], event_name: str, callback_name: str) -> None:
        self._background_tasks.discard(task)
        if not task.cancelled() and task.exception():
            logger.error(
                f"EventBus: ошибка выполнения фоновой задачи '{event_name}' ({callback_name}): {task.exception()!r}"
            )
