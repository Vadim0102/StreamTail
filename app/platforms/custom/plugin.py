from __future__ import annotations

import asyncio
import inspect
import json
import re
import time
from collections import OrderedDict
from typing import Any
from urllib.parse import quote, urlparse

import httpx
import websockets

from app.core.schemas import ChatAuthor, ChatMessage
from app.plugins.base import BasePlugin
from app.utils import http_client
from app.utils.logger import logger


def _path_value(value: Any, path: str) -> Any:
    if not path or path == "$":
        return value
    parts = [part for part in path.removeprefix("$.").split(".") if part]

    def resolve(current: Any, index: int) -> Any:
        if index >= len(parts):
            return current
        part = parts[index]
        if isinstance(current, list):
            if part == "*":
                values = [resolve(item, index + 1) for item in current]
                return [item for value in values for item in (value if isinstance(value, list) else [value])]
            try:
                current = current[int(part)]
            except (ValueError, IndexError):
                return None
        elif isinstance(current, dict):
            current = current.get(part)
        else:
            return None
        return resolve(current, index + 1)

    return resolve(value, 0)


def _format_value(value: Any, variables: dict[str, str]) -> Any:
    if isinstance(value, dict):
        return {key: _format_value(item, variables) for key, item in value.items()}
    if isinstance(value, list):
        return [_format_value(item, variables) for item in value]
    if isinstance(value, str):
        # Один проход: значения подставляются и повторно НЕ разбираются, поэтому текст чата
        # вида "{channel}" не превращается в подстановку на следующей итерации.
        return re.sub(
            r"\{(\w+)\}",
            lambda m: str(variables[m.group(1)]) if m.group(1) in variables else m.group(0),
            value,
        )
    return value


class CustomPlugin(BasePlugin):
    def __init__(self, config: dict[str, Any] | None = None):
        super().__init__(config)
        self._chat_task: asyncio.Task | None = None
        self._websocket = None
        self._seen_ids: OrderedDict[str, bool] = OrderedDict()

    @property
    def display_name(self) -> str:
        return str(self.config.get("name") or self.instance_id).strip()

    @property
    def channel_slug(self) -> str:
        return str(self.config.get("channel") or self.display_name).strip()

    @property
    def brand_color(self) -> str:
        color = str(self.config.get("color") or "#89b4fa").strip()
        return color if re.fullmatch(r"#[0-9a-fA-F]{6}", color) else "#89b4fa"

    def get_icon_image(self):
        from PIL import Image, ImageDraw

        image = Image.new("RGBA", (14, 14), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle([1, 1, 12, 12], radius=3, fill=self.brand_color)
        draw.ellipse([5, 5, 8, 8], fill="#ffffff")
        return image

    @staticmethod
    def _headers(value: Any) -> dict[str, str]:
        if not isinstance(value, dict):
            return {}
        return {str(key): str(item) for key, item in value.items() if item is not None}

    def _url(self, url: str, schemes: tuple[str, ...] = ("http", "https")) -> str:
        formatted = _format_value(url, {
            "channel": quote(self.channel_slug, safe=""),
            "instance_id": quote(self.instance_id, safe=""),
        })
        # Профили можно импортировать: file://, ftp:// и т.п. из чужого конфига не исполняем
        parsed = urlparse(str(formatted).strip())
        if parsed.scheme.lower() not in schemes or not parsed.hostname:
            raise ValueError(f"Недопустимый URL ({'/'.join(schemes)} ожидается): {parsed.scheme or 'без схемы'}")
        return str(formatted).strip()

    async def get_status(self) -> dict[str, Any]:
        url = str(self.config.get("status_url") or "").strip()
        if not url:
            return {
                "platform": self.instance_id,
                "is_live": False,
                "viewers": 0,
                "title": "",
                "game": "",
                "custom_status": "API статуса не настроен",
            }

        method = str(self.config.get("status_method") or "GET").upper()
        headers = self._headers(self.config.get("status_headers"))
        async with http_client.create_client(proxy_url=self.proxy_url, timeout=15.0) as client:
            response = await client.request(method, self._url(url), headers=headers)
            response.raise_for_status()
            payload = response.json()

        live_value = _path_value(payload, str(self.config.get("status_live_path") or "is_live"))
        if live_value is None:
            live_value = _path_value(payload, "live")
        if isinstance(live_value, str):
            is_live = live_value.strip().lower() in {"1", "true", "yes", "online", "live", "started"}
        else:
            is_live = bool(live_value)

        title = _path_value(payload, str(self.config.get("status_title_path") or "title")) or ""
        game = _path_value(payload, str(self.config.get("status_game_path") or "game")) or ""
        viewers = _path_value(payload, str(self.config.get("status_viewers_path") or "viewers")) or 0
        try:
            viewers = int(viewers)
        except (TypeError, ValueError):
            viewers = 0
        return {
            "platform": self.instance_id,
            "is_live": is_live,
            "viewers": viewers,
            "title": str(title),
            "game": str(game),
        }

    async def set_title(self, title: str) -> str:
        return f"{self.display_name}: изменение названия через API не настроено."

    async def set_game(self, game: str) -> str:
        return f"{self.display_name}: изменение категории через API не настроено."

    async def start_chat_listener(self) -> None:
        if self._chat_task and not self._chat_task.done():
            return
        mode = str(self.config.get("chat_mode") or "none").lower()
        if mode == "websocket" and self.config.get("chat_url"):
            self._chat_task = asyncio.create_task(self._websocket_chat_loop())
        elif mode == "polling" and self.config.get("chat_url"):
            self._chat_task = asyncio.create_task(self._poll_chat_loop())
        elif mode not in {"none", "websocket", "polling"}:
            logger.warning("Custom platform %s: unknown chat_mode %r", self.instance_id, mode)

    async def stop_chat_listener(self) -> None:
        if self._websocket:
            await self._websocket.close()
            self._websocket = None
        if self._chat_task:
            self._chat_task.cancel()
            await asyncio.gather(self._chat_task, return_exceptions=True)
            self._chat_task = None

    async def _websocket_chat_loop(self) -> None:
        delay = 3
        while self.enabled:
            try:
                headers = self._headers(self.config.get("chat_headers"))
                url = self._url(str(self.config["chat_url"]), schemes=("ws", "wss"))
                header_arg = (
                    "additional_headers"
                    if "additional_headers" in inspect.signature(websockets.connect).parameters
                    else "extra_headers"
                )
                async with websockets.connect(
                    url,
                    open_timeout=15,
                    **{header_arg: headers},
                ) as websocket:
                    self._websocket = websocket
                    delay = 3
                    subscribe = self.config.get("chat_subscribe")
                    if isinstance(subscribe, (dict, list, str)):
                        variables = {"channel": self.channel_slug, "instance_id": self.instance_id}
                        await websocket.send(json.dumps(_format_value(subscribe, variables), ensure_ascii=False)
                                             if not isinstance(subscribe, str) else _format_value(subscribe, variables))
                    async for raw in websocket:
                        try:
                            payload = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
                            self._process_chat_payload(payload)
                        except (json.JSONDecodeError, TypeError, ValueError) as exc:
                            logger.debug("Custom platform %s: invalid WebSocket chat message: %r", self.instance_id, exc)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Custom platform %s: WebSocket chat failed: %r; reconnect in %ss",
                               self.instance_id, exc, delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 60)
            finally:
                self._websocket = None

    async def _poll_chat_loop(self) -> None:
        interval = max(1.0, min(float(self.config.get("poll_interval") or 5), 300.0))
        while self.enabled:
            try:
                method = str(self.config.get("chat_method") or "GET").upper()
                headers = self._headers(self.config.get("chat_headers"))
                async with http_client.create_client(proxy_url=self.proxy_url, timeout=15.0) as client:
                    response = await client.request(method, self._url(str(self.config["chat_url"])), headers=headers)
                    response.raise_for_status()
                    self._process_chat_payload(response.json())
            except asyncio.CancelledError:
                raise
            except (httpx.HTTPError, json.JSONDecodeError, ValueError) as exc:
                logger.warning("Custom platform %s: chat polling failed: %r", self.instance_id, exc)
            await asyncio.sleep(interval)

    def _process_chat_payload(self, payload: Any) -> None:
        messages_path = str(self.config.get("chat_messages_path") or "")
        messages = _path_value(payload, messages_path) if messages_path else payload
        if isinstance(messages, dict):
            messages = [messages]
        if not isinstance(messages, list):
            return

        for item in messages:
            message_id = _path_value(item, str(self.config.get("chat_id_path") or "id"))
            text = _path_value(item, str(self.config.get("chat_text_path") or "text"))
            if message_id is None or text is None:
                continue
            key = str(message_id)
            if key in self._seen_ids:
                continue
            self._seen_ids[key] = True
            if len(self._seen_ids) > 1000:
                self._seen_ids.popitem(last=False)

            author_value = _path_value(item, str(self.config.get("chat_author_path") or "author"))
            if isinstance(author_value, dict):
                author_name = author_value.get("name") or author_value.get("username") or "User"
                author_id = author_value.get("id") or author_name
                badges = author_value.get("badges") or []
            else:
                author_name = str(author_value or "User")
                author_id = author_name
                badges = []
            if isinstance(badges, str):
                badges = [badges]
            if not isinstance(badges, list):
                badges = []

            timestamp = _path_value(item, str(self.config.get("chat_timestamp_path") or "timestamp"))
            try:
                timestamp = int(timestamp)
                if timestamp < 10_000_000_000:
                    timestamp *= 1000
            except (TypeError, ValueError):
                timestamp = int(time.time() * 1000)

            message = ChatMessage(
                id=key,
                platform=self.instance_id,
                author=ChatAuthor(id=str(author_id), name=str(author_name), badges=[str(b) for b in badges]),
                text=str(text),
                timestamp=timestamp,
            )
            from app.core.service_container import container
            event_bus = container.get("event_bus")
            if event_bus:
                event_bus.emit("chat.message_received", message.to_dict())

    async def send_chat_message(self, text: str, reply_parent_msg_id: str | None = None) -> bool:
        variables = {
            "text": text,
            "channel": self.channel_slug,
            "instance_id": self.instance_id,
            "reply_to": reply_parent_msg_id or "",
        }
        payload_template = self.config.get("send_body", {"text": "{text}"})
        payload = _format_value(payload_template, variables)

        if self._websocket and str(self.config.get("chat_mode") or "").lower() == "websocket":
            # строковый шаблон отправляем как есть: json.dumps(str) давал бы лишнюю JSON-строку в кавычках
            await self._websocket.send(payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False))
            return True

        url = str(self.config.get("send_url") or "").strip()
        if not url:
            logger.warning("Custom platform %s: configure send_url or connect a WebSocket before sending",
                           self.instance_id)
            return False
        method = str(self.config.get("send_method") or "POST").upper()
        headers = self._headers(self.config.get("send_headers"))
        async with http_client.create_client(proxy_url=self.proxy_url, timeout=15.0) as client:
            response = await client.request(method, self._url(url), headers=headers, json=payload)
            response.raise_for_status()
        return True
