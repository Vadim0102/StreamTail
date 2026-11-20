from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, TYPE_CHECKING
from PIL import Image, ImageDraw

if TYPE_CHECKING:
    from PIL import ImageTk


class BasePlugin(ABC):
    """Базовый абстрактный класс плагина интеграции с вещательной платформой."""

    local_chat_echo_required = False

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        self.enabled: bool = False
        self.config: dict[str, Any] = config or {}
        self.name: str = self.__class__.__name__.replace("Plugin", "")
        self.instance_id: str = self.name.lower()
        self._cached_photo_icon: ImageTk.PhotoImage | None = None

    @property
    def proxy_url(self) -> str | None:
        """Прокси этого инстанса: platforms.<instance_id>.proxy_url -> platforms.<тип>.proxy_url -> глобальный."""
        from app.utils import http_client
        return http_client.get_proxy_settings(self.instance_id)

    def get_credential_value(self, key: str, chat: bool = False) -> str:
        """Возвращает значение выбранного credentials-профиля."""
        from app.core.service_container import container

        app_config = container.get("config") or {}
        credentials = app_config.get("credentials", [])
        if not isinstance(credentials, list):
            return ""

        platform_type = self.instance_id.lower().split("__", 1)[0]
        matching = [
            item for item in credentials
            if isinstance(item, dict)
            and str(item.get("platform", "")).lower() == platform_type
            and str(item.get(key, "")).strip()
        ]
        if not matching:
            return ""

        key = "chat_credential_id" if chat else "credential_id"
        selected_id = str(self.config.get(key, "") or "").strip()
        if selected_id:
            selected = next(
                (item for item in matching if str(item.get("id", "")) == selected_id),
                None,
            )
            return str(selected.get(key, "")).strip() if selected else ""

        return str(matching[0].get(key, "")).strip()

    def get_credential_secret(self, chat: bool = False) -> str:
        """Возвращает выбранные для платформы или чата cookies/API-токен."""
        return self.get_credential_value("secret", chat=chat)

    def enable(self) -> None:
        self.enabled = True

    def disable(self) -> None:
        self.enabled = False

    def get_icon_image(self) -> Image.Image:
        """Возвращает PIL Image иконки платформы (14x14 px)."""
        img = Image.new("RGBA", (14, 14), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.rounded_rectangle([0, 1, 13, 12], radius=3, fill="#89b4fa")
        return img

    def get_icon_photo(self) -> ImageTk.PhotoImage | None:
        """Потокобезопасно кэширует и возвращает PhotoImage для Tkinter."""
        if self._cached_photo_icon is None:
            try:
                from PIL import ImageTk

                img = self.get_icon_image()
                if img:
                    self._cached_photo_icon = ImageTk.PhotoImage(img)
            except Exception:
                return None
        return self._cached_photo_icon

    @abstractmethod
    async def get_status(self) -> dict[str, Any]:
        """Возвращает текущие метаданные и онлайн-статус трансляции."""
        pass

    @abstractmethod
    async def set_title(self, title: str) -> str:
        """Обновляет заголовок трансляции."""
        pass

    @abstractmethod
    async def set_game(self, game: str) -> str:
        """Обновляет категорию/игру трансляции."""
        pass

    async def create_stream(self, title: str, game: str = "", description: str = "") -> dict[str, Any]:
        return {"success": False, "error": f"Платформа {self.name} не поддерживает прямое создание стримов."}

    async def publish_stream(self) -> str:
        return f"Платформа {self.name} не поддерживает публикацию через API."

    async def stop_stream(self) -> str:
        return f"Платформа {self.name} не поддерживает завершение трансляций через API."

    async def upload_thumbnail(self, image_path: str) -> str:
        return f"Платформа {self.name} не поддерживает загрузку превью через API."

    # ── Чат взаимодействия ──

    async def start_chat_listener(self) -> None:
        pass

    async def stop_chat_listener(self) -> None:
        pass

    async def send_chat_message(self, text: str, reply_parent_msg_id: str | None = None) -> bool:
        return False

    async def delete_chat_message(self, message_id: str) -> bool:
        return False

    async def ban_chat_user(self, user_id: str, reason: str = "", duration: int | None = None) -> bool:
        return False

    async def pin_chat_message(self, message_id: str, duration: int | None = None) -> bool:
        return False
