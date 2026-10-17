import asyncio
import json
import ssl
import websockets
from app.utils import http_client
from app.utils.reconnect import ReconnectBackoff
from app.utils.log_redact import redact_proxy_url
from app.utils.logger import logger


class TwitchEventSubClient:
    def __init__(self, plugin):
        self.plugin = plugin
        self._task = None
        self._running = False
        self._session_id = None

    async def start(self):
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._websocket_loop())
        logger.info("Twitch EventSub: запущен фоновый real-time клиент веб-сокетов.")

    async def stop(self):
        self._running = False
        if self._task:
            self._task.cancel()
            self._task = None
        logger.info("Twitch EventSub: real-time клиент остановлен.")

    async def _websocket_loop(self):
        backoff = ReconnectBackoff(initial=5, max_backoff=120, label="Twitch EventSub")
        while self._running:
            try:
                await self.plugin._ensure_token_valid()
                if not self.plugin.token or not self.plugin.broadcaster_id:
                    await asyncio.sleep(10)
                    continue

                ssl_context = ssl.create_default_context()
                url = "wss://eventsub.wss.twitch.tv/ws"

                # Сигнатура заголовков для CloudFront WAF
                ws_headers = {
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
                    "Origin": "https://twitch.tv"
                }

                # Автоопределение сигнатуры библиотеки (extra_headers vs additional_headers)
                import inspect
                sig = inspect.signature(websockets.connect)
                connect_kwargs = {}
                if "additional_headers" in sig.parameters:
                    connect_kwargs["additional_headers"] = ws_headers
                else:
                    connect_kwargs["extra_headers"] = ws_headers

                # Поддержка обхода блокировок/проксирования для сокета EventSub
                proxy = http_client.get_proxy_settings(self.plugin.instance_id)
                if proxy:
                    logger.debug(f"Twitch EventSub: туннелирование сокета через прокси-сервер {redact_proxy_url(proxy)}")
                    sock = await asyncio.get_running_loop().run_in_executor(
                        None, http_client.connect_via_proxy_sync, "eventsub.wss.twitch.tv", 443, proxy
                    )
                    ws = await http_client.ws_connect_owned_sock(
                        sock,
                        url,
                        ssl=ssl_context,
                        server_hostname="eventsub.wss.twitch.tv",
                        **connect_kwargs
                    )
                else:
                    ws = await websockets.connect(url, ssl=ssl_context, **connect_kwargs)

                async with ws:
                    backoff.reset()
                    async for raw_message in ws:
                        if not self._running:
                            break
                        data = json.loads(raw_message)
                        await self._handle_message(data)

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Twitch EventSub: сбой веб-сокета: {e!r}. Реконнект через {backoff.current}с...")
                await backoff.wait()

    async def _handle_message(self, data: dict):
        metadata = data.get("metadata", {})
        msg_type = metadata.get("message_type")
        payload = data.get("payload", {})

        if msg_type == "session_welcome":
            session = payload.get("session", {})
            self._session_id = session.get("id")
            logger.info(f"Twitch EventSub: сессия установлена! session_id={self._session_id}")
            # Оформление асинхронных real-time подписок на события канала
            asyncio.create_task(self._subscribe_all())

        elif msg_type == "session_keepalive":
            pass

        elif msg_type == "notification":
            event_type = metadata.get("subscription_type")
            event_data = payload.get("event", {})
            logger.info(f"Twitch EventSub: получено мгновенное уведомление: {event_type}")
            await self._parse_and_emit_event(event_type, event_data)

    async def _subscribe_all(self):
        # Захватываем session_id локально: если за время подписки сокет успеет
        # переподключиться, self._session_id сменится на новый, а старая
        # сессия у Twitch уже перестанет существовать — использовать её дальше
        # бессмысленно (см. session_guard ниже).
        session_id = self._session_id
        if not session_id:
            return

        # Twitch закрывает EventSub-сокет с кодом 4003 ("connection unused"),
        # если для сессии не зарегистрировано ни одной подписки в течение 10с.
        # Раньше три подписки отправлялись ПОСЛЕДОВАТЕЛЬНО отдельными HTTP-
        # запросами — на медленном/проксированном соединении (см. лог, много
        # ConnectError/ConnectTimeout) это легко съедало все 10с, Twitch успевал
        # закрыть сокет, и оставшиеся запросы падали с 400
        # "websocket transport session does not exist or has already
        # disconnected". Отправляем все подписки параллельно и ограничиваем
        # каждую разумным таймаутом, чтобы уложиться в окно Twitch.
        subscriptions = [
            {"type": "stream.online", "version": "1"},
            {"type": "stream.offline", "version": "1"},
            {"type": "channel.update", "version": "2"}
        ]

        headers = {
            "Client-Id": self.plugin.token_data.get("client_id", self.plugin.client_id),
            "Authorization": f"Bearer {self.plugin.token}",
            "Content-Type": "application/json"
        }

        async def _subscribe_one(client, sub):
            # Сессия уже сменилась (сокет успел переподключиться) — эта
            # подписка всё равно будет отклонена Twitch, не тратим на неё время.
            if self._session_id != session_id:
                return
            payload = {
                "type": sub["type"],
                "version": sub["version"],
                "condition": {
                    "broadcaster_user_id": str(self.plugin.broadcaster_id)
                },
                "transport": {
                    "method": "websocket",
                    "session_id": session_id
                }
            }
            try:
                resp = await client.post(
                    "https://api.twitch.tv/helix/eventsub/subscriptions",
                    headers=headers,
                    json=payload
                )
                if resp.status_code in (200, 201, 202):
                    logger.debug(f"Twitch EventSub: подписка на {sub['type']} успешно зарегистрирована")
                elif self._session_id != session_id:
                    # Сессия сменилась пока ждали ответ — 400 здесь ожидаем и не показателен.
                    logger.debug(
                        f"Twitch EventSub: подписка на {sub['type']} отклонена ({resp.status_code}) "
                        "для уже закрытой сессии, реконнект уже произошёл."
                    )
                else:
                    logger.error(
                        f"Twitch EventSub: ошибка регистрации {sub['type']} ({resp.status_code}): {resp.text}")
            except Exception as e:
                logger.error(f"Twitch EventSub: исключение при регистрации подписки {sub['type']}: {e!r}")

        async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=8.0) as client:
            await asyncio.gather(*(_subscribe_one(client, sub) for sub in subscriptions))

    async def _parse_and_emit_event(self, event_type: str, event: dict):
        from app.core.service_container import container
        bus = container.get("event_bus")
        if not bus:
            return

        status = {
            "platform": self.plugin.instance_id,
            "is_live": False,
            "viewers": 0,
            "title": "",
            "game": ""
        }

        # Быстрый опрос статуса через API Helix, чтобы получить точные метаданные без ожидания
        try:
            fetched = await self.plugin.get_status()
            if isinstance(fetched, dict):
                status.update(fetched)
        except Exception:
            pass
        # get_status() не возвращает ключ platform, а подписчик шины без него игнорирует событие;
        # ключ должен совпадать с instance_id плагина (в нижнем регистре, как в PluginManager)
        status["platform"] = self.plugin.instance_id

        if event_type == "stream.online":
            status["is_live"] = True
            logger.info("🔔 Twitch EventSub: Канал вышел В ЭФИР (🟢 LIVE)!")
        elif event_type == "stream.offline":
            status["is_live"] = False
            status["viewers"] = 0
            logger.info("🔔 Twitch EventSub: Трансляция ЗАВЕРШЕНА (🔴 ОФФЛАЙН)!")
        elif event_type == "channel.update":
            status["title"] = event.get("title", status["title"])
            status["game"] = event.get("category_name", status["game"])
            logger.info(f"🔔 Twitch EventSub: Смена метаданных: «{status['title']}» | {status['game']}")

        # Мгновенная публикация статуса в шину событий приложения
        bus.emit("stream.status_checked", status)
