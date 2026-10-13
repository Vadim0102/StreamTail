import asyncio
import time
from typing import Any
from app.core.event_bus import EventBus, EventType
from app.utils.log_redact import redact
from app.utils.logger import logger


class Scheduler:
    """Интеллектуальный планировщик периодического опроса платформ с механизмом Exponential Backoff."""

    def __init__(self, event_bus: EventBus, plugin_manager: Any) -> None:
        self.event_bus = event_bus
        self.plugin_manager = plugin_manager
        self.running = False
        self._task: asyncio.Task[None] | None = None
        self._failures: dict[str, int] = {}
        self._next_allowed_check: dict[str, float] = {}

    def start(self, interval: int = 15) -> None:
        if self.running:
            return
        self.running = True
        self._task = asyncio.create_task(self._loop(interval))
        logger.info(f"⏱ Планировщик запущен (Базовый интервал: {interval}с)")

    def stop(self) -> None:
        self.running = False
        if self._task and not self._task.done():
            self._task.cancel()
        logger.info("🛑 Планировщик остановлен.")

    async def _loop(self, default_interval: int) -> None:
        while self.running:
            interval = self.plugin_manager.config.get("app", {}).get("check_interval", default_interval)
            now = time.time()
            tasks = []

            for name, plugin in self.plugin_manager.all().items():
                if plugin.enabled:
                    allowed_time = self._next_allowed_check.get(name, 0.0)
                    if now < allowed_time:
                        continue

                    tasks.append(self._check_plugin_status(name, plugin, interval))

            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)

            await asyncio.sleep(interval)

    async def _check_plugin_status(self, platform_name: str, plugin: Any, interval: int) -> None:
        try:
            status = await asyncio.wait_for(plugin.get_status(), timeout=15)
            status["platform"] = platform_name
            self.event_bus.emit(EventType.STREAM_STATUS_CHECKED, status)

            # Сброс ошибок после успешной проверки
            self._failures[platform_name] = 0
            self._next_allowed_check[platform_name] = 0.0

        except asyncio.CancelledError:
            raise
        except Exception as e:
            failures = self._failures.get(platform_name, 0) + 1
            self._failures[platform_name] = failures
            error_detail = redact(str(e))[:1000] or type(e).__name__

            err_text = "Таймаут соединения" if "Timeout" in type(e).__name__ or "Connect" in type(e).__name__ else f"{e!r}"

            if failures == 1:
                # Первичный одиночный сбой — пробуем в следующем стандартном цикле без паузы
                self._next_allowed_check[platform_name] = time.time() + interval
                logger.debug(
                    f"Временный сбой проверки статуса {platform_name} (#1): "
                    f"{redact(err_text)}. Повтор через {interval}с."
                )
            else:
                penalty = min(interval * (2 ** (failures - 1)), 600)
                self._next_allowed_check[platform_name] = time.time() + penalty
                logger.warning(
                    f"Ошибка проверки статуса {platform_name} (сбой #{failures}): "
                    f"{redact(err_text)}. "
                    f"Пауза запросов на {penalty}с."
                )

            self.event_bus.emit(
                EventType.STREAM_STATUS_CHECKED,
                {
                    "platform": platform_name,
                    "is_live": False,
                    "viewers": 0,
                    "title": "",
                    "game": "",
                    "custom_status": "⚠️ НЕТ СВЯЗИ",
                    "error": error_detail,
                    "checked_at": int(time.time()),
                },
            )
