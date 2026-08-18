import asyncio
import time
from app.utils.logger import logger

try:
    from plyer import notification

    PLYER_AVAILABLE = True
except ImportError:
    PLYER_AVAILABLE = False


class NotificationService:
    def __init__(self, event_bus):
        self.cache = {}
        self.last_notified_time = {}
        self.cooldown_seconds = 120  # Минимальный интервал между повторными уведомлениями (2 минуты)
        event_bus.subscribe("stream.status_checked", self.on_status_change)

    def _show_toast(self, msg: str):
        try:
            notification.notify(
                title="StreamTail",
                message=msg,
                app_name="StreamTail",
                timeout=5
            )
        except Exception as e:
            logger.debug(f"Plyer не смог показать Toast: {e}")

    async def on_status_change(self, data: dict):
        platform = data.get("platform")
        if not platform:
            return

        is_live = data.get("is_live", False)
        prev_status = self.cache.get(platform)

        # Оповещаем только при реальном изменении статуса
        if prev_status is not None and prev_status != is_live:
            now = time.time()
            last_time = self.last_notified_time.get(platform, 0)

            # Кулдаун 120 секунд защищает от спама при мигании сети или быстром включении/выключении
            if now - last_time >= self.cooldown_seconds:
                status_str = "В ЭФИРЕ 🟢" if is_live else "ОФФЛАЙН 🔴"
                msg = f"{platform} теперь {status_str}!"
                logger.info(f"🔔 Уведомление: {msg}")

                self.last_notified_time[platform] = now

                if PLYER_AVAILABLE:
                    loop = asyncio.get_running_loop()
                    loop.run_in_executor(None, self._show_toast, msg)
            else:
                logger.debug(
                    f"NotificationService: Пропущено частое уведомление для {platform} (кулдаун {self.cooldown_seconds}с)"
                )

        self.cache[platform] = is_live
