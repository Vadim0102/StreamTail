import asyncio
import hashlib
import inspect
import json
import ssl
import time
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import websockets

from app.core.event_bus import EventBus, EventType
from app.core.schemas import ChatAuthor, ChatMessage
from app.utils import db, http_client
from app.utils.log_redact import redact
from app.utils.logger import logger


class DonationAlertsService:
    """Получает события DonationAlerts и публикует их в общей ленте чата."""

    API_URL = "https://www.donationalerts.com/api/v1"
    SOCKET_URL = "wss://centrifugo.donationalerts.com/connection/websocket"

    def __init__(self, event_bus: EventBus) -> None:
        self.event_bus = event_bus
        self.config: dict[str, Any] = {}
        self._task: asyncio.Task | None = None
        self._connection = None
        self._stopping = False
        self._closed = False
        self._configure_lock = asyncio.Lock()
        self._stage = "ожидание"

    async def configure(self, config: dict[str, Any]) -> None:
        async with self._configure_lock:
            if self._closed:
                return
            self.config = dict(config or {})
            await self.stop()
            from app.auth.token_store import get_token
            has_saved_oauth = bool(get_token("donationalerts"))
            if self.config.get("enabled") and (
                str(self.config.get("token") or "").strip() or has_saved_oauth
            ):
                self._stopping = False
                self._task = asyncio.create_task(self._run())

    async def shutdown(self) -> None:
        async with self._configure_lock:
            self._closed = True
            await self.stop()

    async def stop(self) -> None:
        self._stopping = True
        connection = self._connection
        if connection:
            await connection.close()
        task = self._task
        self._task = None
        if task and task is not asyncio.current_task():
            try:
                await asyncio.wait_for(task, timeout=3)
            except asyncio.TimeoutError:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def _run(self) -> None:
        retry_delay = 5
        last_warning_at = None
        has_connected = False
        outage_was_logged = False
        while not self._stopping:
            connection = None
            connected_at = 0.0
            try:
                self._stage = "подключение к DonationAlerts Centrifugo"
                connection = await self._connect()
                self._connection = connection
                connected_at = asyncio.get_running_loop().time()
                if not has_connected:
                    logger.info("DonationAlerts: подключение к событиям донатов установлено.")
                elif outage_was_logged:
                    logger.info("DonationAlerts: подключение к событиям донатов восстановлено.")
                    outage_was_logged = False
                has_connected = True
                async with connection:
                    while not self._stopping:
                        try:
                            packet = await asyncio.wait_for(connection.recv(), timeout=60)
                        except asyncio.TimeoutError:
                            continue

                        if not isinstance(packet, str):
                            continue
                        try:
                            event = json.loads(packet)
                        except json.JSONDecodeError:
                            logger.debug("DonationAlerts Centrifugo прислал не-JSON WebSocket frame.")
                            continue
                        await self._handle_push(event, connection)
                if not self._stopping:
                    raise ConnectionError("Centrifugo WebSocket-соединение закрыто сервером")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if not self._stopping:
                    now = asyncio.get_running_loop().time()
                    if connected_at and now - connected_at >= 60:
                        retry_delay = 5
                        last_warning_at = None
                    if last_warning_at is None or now - last_warning_at >= 60:
                        details = str(exc).strip() or repr(exc)
                        logger.warning(
                            f"DonationAlerts: соединение прервано на этапе «{self._stage}» "
                            f"({type(exc).__name__}): {redact(details)[:500]}"
                        )
                        last_warning_at = now
                        outage_was_logged = True
            finally:
                if connection:
                    await connection.close()
                if self._connection is connection:
                    self._connection = None
            if not self._stopping:
                await asyncio.sleep(retry_delay)
                retry_delay = min(retry_delay * 2, 60)

    async def _connect(self):
        from app.auth import donationalerts_auth
        from app.auth.token_store import get_token, is_token_valid

        self._stage = "получение OAuth-токена"
        stored = get_token("donationalerts") or {}
        access_token = str(stored.get("access_token") or self.config.get("token") or "").strip()
        if stored.get("access_token") and not is_token_valid("donationalerts"):
            refresh_token = stored.get("refresh_token")
            client_id = str(self.config.get("client_id") or stored.get("client_id") or "")
            client_secret = str(self.config.get("client_secret") or stored.get("client_secret") or "")
            if not refresh_token or not client_id or not client_secret:
                raise RuntimeError("OAuth-токен DonationAlerts истёк; повторите авторизацию.")
            if not await donationalerts_auth.refresh(client_id, client_secret, refresh_token):
                raise RuntimeError("Не удалось обновить OAuth-токен DonationAlerts; повторите авторизацию.")
            stored = get_token("donationalerts") or {}
            access_token = str(stored.get("access_token") or "").strip()
        if not access_token:
            raise RuntimeError("Не задан OAuth access token DonationAlerts.")

        self._stage = "получение Centrifugo-токена и ID аккаунта"
        async with http_client.create_client(
            proxy_url=http_client.get_proxy_settings("donationalerts"),
            timeout=15.0,
        ) as client:
            profile_response = await client.get(
                f"{self.API_URL}/user/oauth",
                headers={"Authorization": f"Bearer {access_token}"},
            )
            if profile_response.status_code != 200:
                raise RuntimeError(
                    f"DonationAlerts /user/oauth вернул HTTP {profile_response.status_code}; "
                    "проверьте OAuth-токен и разрешения приложения."
                )
            profile = profile_response.json().get("data", {})
            user_id = str(profile.get("id") or "")
            socket_token = str(profile.get("socket_connection_token") or "")
            if not user_id or not socket_token:
                raise RuntimeError(
                    "DonationAlerts не вернул user ID или socket_connection_token; "
                    "переавторизуйте приложение с разрешениями oauth-user-show и oauth-donation-subscribe."
                )

        self._stage = "открытие WebSocket Centrifugo"
        connect_kwargs = {"ssl": ssl.create_default_context(), "ping_interval": None, "open_timeout": 20}
        proxy = http_client.get_proxy_settings("donationalerts")
        if proxy is not None and "proxy" in inspect.signature(websockets.connect).parameters:
            connect_kwargs["proxy"] = None
        if proxy:
            sock = await asyncio.get_running_loop().run_in_executor(
                None, http_client.connect_via_proxy_sync, "centrifugo.donationalerts.com", 443, proxy
            )
            connection = await http_client.ws_connect_owned_sock(
                sock,
                self.SOCKET_URL,
                server_hostname="centrifugo.donationalerts.com",
                **connect_kwargs,
            )
        else:
            connection = await websockets.connect(self.SOCKET_URL, **connect_kwargs)

        try:
            self._stage = "авторизация в Centrifugo"
            await connection.send(json.dumps({"params": {"token": socket_token}, "id": 1}))
            auth_response = await self._receive_reply(connection, 1)
            centrifugo_client_id = str(
                (auth_response.get("result") or {}).get("client") or ""
            )
            if not centrifugo_client_id:
                raise RuntimeError("Centrifugo не вернул ID WebSocket-клиента.")

            channel = f"$alerts:donation_{user_id}"
            self._stage = "подписка на канал донатов"
            async with http_client.create_client(
                proxy_url=http_client.get_proxy_settings("donationalerts"),
                timeout=15.0,
            ) as client:
                subscribe_response = await client.post(
                    f"{self.API_URL}/centrifuge/subscribe",
                    headers={"Authorization": f"Bearer {access_token}"},
                    json={"channels": [channel], "client": centrifugo_client_id},
                )
                if subscribe_response.status_code != 200:
                    raise RuntimeError(
                        f"DonationAlerts /centrifuge/subscribe вернул HTTP "
                        f"{subscribe_response.status_code}; проверьте scope oauth-donation-subscribe."
                    )
                channel_entries = subscribe_response.json().get("channels", [])
            channel_token = next(
                (
                    str(item.get("token") or "")
                    for item in channel_entries
                    if item.get("channel") == channel
                ),
                "",
            )
            if not channel_token:
                raise RuntimeError("DonationAlerts не выдал токен подписки на канал донатов.")

            await connection.send(json.dumps({
                "params": {"channel": channel, "token": channel_token},
                "method": 1,
                "id": 2,
            }))
            self._stage = "ожидание подтверждения подписки"
            subscription_response = await self._receive_reply(connection, 2)
            if "result" not in subscription_response:
                raise RuntimeError("Centrifugo не подтвердил подписку на канал донатов.")
            self._stage = "получение событий донатов"
            return connection
        except BaseException:
            await connection.close()
            raise

    async def _handle_push(self, event: Any, connection) -> None:
        if not isinstance(event, dict) or not isinstance(event.get("push"), dict):
            return
        push = event["push"]
        if "ping" in push:
            await connection.send(json.dumps({"pong": {}}))
        publication = push.get("pub")
        if isinstance(publication, dict) and publication.get("data") is not None:
            await self._on_donation(publication["data"])

    async def _receive_reply(self, connection, request_id: int) -> dict:
        deadline = asyncio.get_running_loop().time() + 15
        while True:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise TimeoutError("Centrifugo не ответил на команду авторизации/подписки.")
            packet = await asyncio.wait_for(connection.recv(), timeout=remaining)
            if not isinstance(packet, str):
                continue
            try:
                response = json.loads(packet)
            except json.JSONDecodeError as exc:
                raise RuntimeError("Centrifugo прислал некорректный JSON-ответ.") from exc
            if isinstance(response, dict) and response.get("id") == request_id:
                if response.get("error"):
                    error = response["error"]
                    raise RuntimeError(
                        f"Centrifugo отклонил команду {request_id}: "
                        f"code={error.get('code')}, message={error.get('message', '')}"
                    )
                return response
            await self._handle_push(response, connection)

    async def _on_donation(self, payload: Any) -> None:
        try:
            donation = json.loads(payload) if isinstance(payload, str) else payload
            if not isinstance(donation, dict):
                raise ValueError("ожидался JSON-объект доната")

            username = str(donation.get("username") or donation.get("name") or "Аноним")[:120]
            amount = str(donation.get("amount") or "")[:64]
            currency = str(donation.get("currency") or donation.get("currency_code") or "")[:12]
            amount_main = str(
                donation.get("amount_in_user_currency")
                or donation.get("amount_main")
                or amount
            )[:64]
            amount_value = Decimal(amount_main)
            minimum = Decimal(str(self.config.get("minimum_amount", 0) or 0))
            if not amount_value.is_finite() or not minimum.is_finite() or amount_value < minimum:
                return

            message_text = str(donation.get("message") or "")[:1000]
            external_id = str(donation.get("id") or donation.get("donation_id") or "")[:200]
            if not external_id:
                canonical = json.dumps(donation, sort_keys=True, ensure_ascii=False, default=str)
                external_id = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
            raw_timestamp = donation.get("created_at") or donation.get("timestamp") or 0
            try:
                received_at = int(raw_timestamp)
            except (TypeError, ValueError):
                try:
                    received_at = int(datetime.fromisoformat(str(raw_timestamp)).timestamp())
                except (TypeError, ValueError, OverflowError):
                    received_at = 0
            if 0 < received_at < 10_000_000_000:
                received_at *= 1000
            if not received_at:
                received_at = int(time.time() * 1000)

            saved = await asyncio.to_thread(
                db.db_manager.save_donation,
                external_id,
                username,
                amount,
                currency,
                amount_main,
                message_text,
                received_at,
            )
            if not saved:
                return

            text_parts = []
            if self.config.get("show_amount", True):
                text_parts.append(f"{amount} {currency}".strip())
            if self.config.get("show_message", True) and message_text:
                text_parts.append(message_text)
            text = " — ".join(text_parts) or "Новый донат"
            author_id = str(donation.get("user_id") or username)
            message = ChatMessage(
                id=f"donationalerts_{external_id}",
                platform="donationalerts",
                author=ChatAuthor(id=author_id, name=username, badges=["donor"]),
                text=text,
                timestamp=received_at,
            ).to_dict()
            message["donation"] = True
            self.event_bus.emit(EventType.CHAT_MESSAGE_RECEIVED, message)
        except (InvalidOperation, TypeError, ValueError, json.JSONDecodeError) as exc:
            logger.warning(f"DonationAlerts: некорректное событие доната: {exc!r}")
        except Exception as exc:
            logger.error(f"DonationAlerts: не удалось обработать донат: {exc!r}")
