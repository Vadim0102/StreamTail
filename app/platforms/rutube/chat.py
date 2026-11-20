import asyncio
import time
from collections import OrderedDict
import httpx
from app.core.schemas import ChatMessage, ChatAuthor
from app.utils import http_client
from app.utils.reconnect import ReconnectBackoff
from app.utils.logger import logger


class RutubeChatClient:
    def __init__(self, plugin):
        self.plugin = plugin
        self._task = None
        self._running = False
        self._last_timestamp = "0"
        # Скользящее окно OrderedDict вместо set с полным сбросом
        self._processed_msg_ids = OrderedDict()
        self._max_processed_ids = 1000

    async def start(self):
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._poll_loop())
        logger.info("RUTUBE Chat: запущен фоновый опрос чата.")

    async def stop(self):
        self._running = False
        if self._task:
            self._task.cancel()
            self._task = None
        logger.info("RUTUBE Chat: опрос чата остановлен.")

    async def send_message(self, text: str, reply_parent_msg_id: str = None) -> bool:
        if not self.plugin.chat_token:
            logger.warning("RUTUBE Chat: Нет токена/кук для отправки сообщения.")
            return False

        broadcast_id = await self._resolve_broadcast_id()
        if not broadcast_id:
            logger.warning("RUTUBE Chat: Не удалось определить ID трансляции для отправки.")
            return False

        url = f"https://rutube.ru/api/chat/{broadcast_id}/"
        headers = dict(self.plugin.chat_headers)
        headers["Content-Type"] = "application/json"
        headers["Origin"] = "https://rutube.ru"
        headers["Referer"] = f"https://rutube.ru/live/chat/{broadcast_id}/"

        payload = {"text": text}
        if reply_parent_msg_id:
            payload["parent_id"] = str(reply_parent_msg_id)

        try:
            async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=10.0) as client:
                resp = await client.post(url, headers=headers, json=payload)
                self.plugin._warn_stale_credentials(resp.status_code, "чат API")
                if resp.status_code in (200, 201):
                    data = resp.json()
                    msg_id = data.get("id")
                    if msg_id:
                        self.plugin._last_real_id = str(msg_id)
                        self._processed_msg_ids[str(msg_id)] = True
                        if len(self._processed_msg_ids) > self._max_processed_ids:
                            self._processed_msg_ids.popitem(last=False)
                    return True
                else:
                    logger.error(
                        f"RUTUBE Chat: ошибка отправки (HTTP {resp.status_code}): {resp.text[:150]}"
                    )
        except Exception as e:
            logger.error(f"RUTUBE Chat: исключение при отправке сообщения: {e!r}")

        return False

    async def _resolve_broadcast_id(self) -> str:
        bid = self.plugin.broadcast_id
        if bid:
            return bid

        try:
            broadcasts = await self.plugin.get_broadcasts()
            if self.plugin.broadcast_id:
                return self.plugin.broadcast_id
            if broadcasts:
                preferred = next((b for b in broadcasts if b.get("status") == "wait"), None)
                preferred = preferred or next(
                    (b for b in broadcasts if b.get("status") in ("live", "actual", "online")),
                    None,
                )
                if preferred:
                    self.plugin._auto_broadcast_id = preferred["id"]
                    return preferred["id"]
        except Exception as e:
            logger.debug(f"RUTUBE Chat: ошибка автоопределения broadcast_id: {e!r}")

        return ""

    async def _poll_loop(self):
        backoff = ReconnectBackoff(initial=3, max_backoff=60, label="RUTUBE Chat")
        initial_history_loaded = False

        while self._running:
            try:
                broadcast_id = await self._resolve_broadcast_id()
                if not broadcast_id:
                    await asyncio.sleep(5)
                    continue

                if not initial_history_loaded:
                    await self._fetch_initial_history(broadcast_id)
                    initial_history_loaded = True

                await self._poll_chat(broadcast_id)
                backoff.reset()
                await asyncio.sleep(3)

            except asyncio.CancelledError:
                break
            except (httpx.RemoteProtocolError, httpx.ReadError, httpx.NetworkError, httpx.TimeoutException, httpx.HTTPError) as e:
                logger.debug(
                    f"RUTUBE Chat: сетевое переподключение (сброс соединения сервером): {e!r}. "
                    f"Реконнект через {backoff.current}с..."
                )
                await backoff.wait()
            except Exception as e:
                logger.error(f"RUTUBE Chat: ошибка опроса: {e!r}. Реконнект через {backoff.current}с...")
                await backoff.wait()

    async def _fetch_initial_history(self, broadcast_id: str):
        url = f"https://rutube.ru/api/chat/{broadcast_id}"
        params = {
            "time": "0",
            "direction": "present",
            "format": "json",
            "only_active": "true"
        }
        try:
            async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=10.0) as client:
                resp = await client.get(url, headers=self.plugin.chat_headers, params=params)
                self.plugin._warn_stale_credentials(resp.status_code, "чат API")
                if resp.status_code == 200:
                    data = resp.json()
                    try:
                        from app.utils import raw_log
                        raw_log.write_raw("rutube", data, event="history_fetch", redact=True)
                    except Exception:
                        pass
                    self._last_timestamp = str(data.get("timestamp") or "0")
                    results = data.get("results", []) or []
                    self._process_results(results, is_history=True)
        except Exception as e:
            logger.debug(f"RUTUBE Chat: ошибка выгрузки истории чата: {e!r}")
        finally:
            from app.core.service_container import container
            bus = container.get("event_bus")
            if bus:
                bus.emit("chat.history_loaded", {"platform": self.plugin.instance_id})

    async def _poll_chat(self, broadcast_id: str):
        url = f"https://rutube.ru/api/chat/{broadcast_id}"
        params = {
            "time": self._last_timestamp,
            "direction": "present",
            "format": "json",
            "only_active": "true"
        }
        async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=10.0) as client:
            resp = await client.get(url, headers=self.plugin.chat_headers, params=params)
            self.plugin._warn_stale_credentials(resp.status_code, "чат API")
            if resp.status_code == 200:
                data = resp.json()
                try:
                    from app.utils import raw_log
                    raw_log.write_raw("rutube", data, event="poll", redact=True)
                except Exception:
                    pass
                new_ts = data.get("timestamp")
                if new_ts and new_ts != "0":
                    self._last_timestamp = str(new_ts)

                results = data.get("results", []) or []
                self._process_results(results)

    def _process_results(self, results: list, is_history: bool = False):
        from app.core.service_container import container
        bus = container.get("event_bus")
        if not bus:
            return

        for item in results:
            if not isinstance(item, dict):
                continue

            payload = item.get("payload") if "payload" in item else item
            if not isinstance(payload, dict):
                continue

            msg_id = str(payload.get("id") or "")
            if not msg_id or msg_id in self._processed_msg_ids:
                continue

            self._processed_msg_ids[msg_id] = True
            if len(self._processed_msg_ids) > self._max_processed_ids:
                self._processed_msg_ids.popitem(last=False)

            text = payload.get("text", "").strip()
            if not text:
                continue

            user_data = payload.get("user") or {}
            user_id = str(user_data.get("id") or "")
            user_name = user_data.get("name") or "Anonymous"
            avatar_url = user_data.get("avatar_url")

            channel_id = str(self.plugin.channel_id)
            is_owner = (user_id == channel_id) or user_data.get("is_official", False)
            badges = []
            if is_owner:
                badges.append("owner")

            author = ChatAuthor(
                id=user_id,
                name=user_name,
                avatar_url=avatar_url,
                is_owner=is_owner,
                is_mod=is_owner,
                badges=badges
            )

            created_ts_real = payload.get("created_ts_real") or item.get("created_ts_real")
            if created_ts_real:
                try:
                    timestamp = int(float(created_ts_real) * 1000)
                except Exception:
                    timestamp = int(time.time() * 1000)
            else:
                timestamp = int(time.time() * 1000)

            chat_msg = ChatMessage(
                id=msg_id,
                platform=self.plugin.instance_id,
                author=author,
                text=text,
                timestamp=timestamp,
                is_history=is_history
            )

            bus.emit("chat.message_received", chat_msg.to_dict())
