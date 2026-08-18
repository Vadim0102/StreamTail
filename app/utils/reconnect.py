import asyncio
from app.utils.logger import logger


class ReconnectBackoff:
    """
    Общий помощник для экспоненциального backoff при переподключении
    (WebSocket-слушатели чатов, EventSub и т.п.).

    Раньше каждый реконнект-цикл (GoodGame/Kick/VK/Rutube/Twitch EventSub)
    вручную дублировал одну и ту же логику:
        backoff = 5
        ...
        await asyncio.sleep(backoff)
        backoff = min(backoff * 2, 120)
        ...
        backoff = 5  # сброс после успешного подключения

    Вынесено сюда, чтобы не держать пять почти идентичных копий в разных
    файлах и не рассинхронизировать их при будущих правках.
    """

    def __init__(self, initial: float = 5, multiplier: float = 2, max_backoff: float = 120, label: str = None):
        self.initial = initial
        self.multiplier = multiplier
        self.max_backoff = max_backoff
        self.current = initial
        self.label = label
        self._attempts = 0

    def reset(self) -> None:
        """Вызывать сразу после успешного подключения."""
        if self._attempts > 0 and self.label:
            logger.info(f"{self.label}: соединение восстановлено (после {self._attempts} неудачных попыток).")
        self._attempts = 0
        self.current = self.initial

    async def wait(self) -> None:
        """Ждать текущий интервал и увеличить его для следующей попытки."""
        self._attempts += 1
        await asyncio.sleep(self.current)
        self.current = min(self.current * self.multiplier, self.max_backoff)
