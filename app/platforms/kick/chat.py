import asyncio
import json
import ssl
import time
import re
import inspect
import urllib.parse
from collections import OrderedDict
from datetime import datetime
import websockets

from app.core.schemas import ChatMessage, ChatAuthor
from app.utils import http_client, token_parser
from app.utils.reconnect import ReconnectBackoff
from app.utils.logger import logger
from app.utils import raw_log
from app.utils.emotes import build_emote_img, replace_emote_words


# Имя смайла — только «словесные» символы и дефис: кавычки/скобки в имени позволяли внедрять атрибуты в <img>
KICK_EMOTE_REGEX = re.compile(r'\[emote:(\d+):([\w\-]+)\]', re.IGNORECASE)
PUSHER_APP_KEY = "32cbd69e4b950bf97679"


def _kick_send_response_ok(resp) -> tuple[bool, str]:
    """
    HTTP 200/201 у Kick не гарантирует, что сообщение реально долетело до чата:
    - Cloudflare иногда отдаёт JS-challenge страницу с кодом 200 вместо 403;
    - веб-эндпоинт может вернуть 200 с телом, где явно указана ошибка
      (например при неверном/устаревшем chatroom_id, полученном как fallback
      через broadcaster_id — см. _resolve_channel_ids).
    Возвращает (успех, причина_отказа_для_лога).
    """
    text = resp.text or ""
    stripped = text.lstrip()[:20].lower()
    if stripped.startswith("<!doctype") or stripped.startswith("<html"):
        return False, "получен HTML вместо JSON (похоже на Cloudflare challenge)"

    try:
        data = resp.json()
    except Exception:
        # Пустое тело или не-JSON при статусе 200/201 обычно тоже означает
        # успех у части Kick-эндпоинтов (пустой ответ на POST) — не считаем
        # это отказом само по себе.
        return True, ""

    if isinstance(data, dict):
        status_block = data.get("status")
        if isinstance(status_block, dict):
            err = status_block.get("error")
            if err:
                return False, f"status.error={err!r}, message={status_block.get('message')!r}"
        if data.get("error"):
            return False, f"error={data.get('error')!r}"
        msg = str(data.get("message") or "")
        if msg and msg.lower() not in ("ok", "success", ""):
            return False, f"message={msg!r}"

    return True, ""


def _replace_kick_emotes(text: str, extra_emotes_map: dict = None) -> str:
    if not text:
        return text

    def replace_kick_match(match):
        e_id = match.group(1)
        e_name = match.group(2)
        e_url = f"https://files.kick.com/emotes/{e_id}/fullsize"
        return build_emote_img(e_url, e_name)

    text = KICK_EMOTE_REGEX.sub(replace_kick_match, text)

    if extra_emotes_map:
        text = replace_emote_words(text, extra_emotes_map)

    return text


class KickChatClient:
    def __init__(self, plugin):
        self.plugin = plugin
        self._task = None
        self._ping_task = None
        self._chat_running = False
        self._ws = None
        self._chatroom_id = None
        self._channel_id = None
        self._resolved_slug = None
        self._processed_msg_ids = OrderedDict()
        self._max_processed_ids = 1000
        self._extra_emotes = {}
        self._history_loaded_once = False

    async def start(self):
        if self._chat_running:
            return
        self._chat_running = True
        self._task = asyncio.create_task(self._websocket_loop())
        logger.info("Kick Chat: запущен фоновый сокет-слушатель.")

    async def stop(self):
        self._chat_running = False
        if self._ping_task:
            self._ping_task.cancel()
            self._ping_task = None
        if self._ws:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None
        if self._task:
            self._task.cancel()
            self._task = None
        logger.info("Kick Chat: сокет-слушатель остановлен.")

    async def _preload_channel_emotes(self, channel_slug: str):
        if not channel_slug:
            return

        for endpoint in [f"https://kick.com/api/v2/channels/{channel_slug}", f"https://kick.com/api/v1/channels/{channel_slug}"]:
            try:
                async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=10.0) as client:
                    resp = await client.get(endpoint, headers=self.plugin.chat_headers)
                    if resp.status_code == 200:
                        data = resp.json()
                        emotes = data.get("emotes", [])
                        count = 0
                        if isinstance(emotes, list):
                            for e in emotes:
                                if isinstance(e, dict):
                                    e_name = e.get("name")
                                    e_id = e.get("id")
                                    if e_name and e_id:
                                        self._extra_emotes[e_name] = f"https://files.kick.com/emotes/{e_id}/fullsize"
                                        count += 1
                        if count > 0:
                            logger.info(f"Kick Chat: Загружено {count} родных смайлов канала #{channel_slug}.")
                            break
            except Exception as e:
                logger.debug(f"Kick Chat: ошибка загрузки смайлов Kick ({endpoint}): {e!r}")

        try:
            async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=10.0) as client:
                resp = await client.get(f"https://7tv.io/v3/users/kick/{channel_slug}")
                if resp.status_code == 200:
                    data = resp.json()
                    emote_set = data.get("emote_set", {}).get("emotes", [])
                    count = 0
                    for e in emote_set:
                        if isinstance(e, dict):
                            e_name = e.get("name")
                            e_id = e.get("id")
                            if e_name and e_id:
                                self._extra_emotes[e_name] = f"https://cdn.7tv.app/emote/{e_id}/2x.webp"
                                count += 1
                    if count > 0:
                        logger.info(f"Kick Chat: Загружено {count} смайлов 7TV для Kick #{channel_slug}.")
        except Exception as e:
            logger.debug(f"Kick Chat: ошибка загрузки 7TV смайлов для Kick: {e!r}")

    async def _resolve_channel_ids(self) -> tuple[str, str]:
        slug = await self.plugin._fetch_user_login()
        if not slug:
            logger.warning("Kick Chat: Имя канала не заполнено! Укажите ваш никнейм (например, vadimzaa) в Настройках -> Kick.")
            return "", ""

        if self._resolved_slug != slug:
            self._chatroom_id = None
            self._channel_id = None
            self._resolved_slug = slug

        if self._chatroom_id and self._channel_id:
            return self._chatroom_id, self._channel_id

        # 1. Запросы с куками пользователя (обходит Cloudflare 403)
        headers_list = [self.plugin.chat_headers, self.plugin.public_headers]

        endpoints = [
            f"https://kick.com/api/v2/channels/{slug}",
            f"https://web.kick.com/api/v1/channels/{slug}",
            f"https://kick.com/api/v1/channels/{slug}"
        ]

        for hdrs in headers_list:
            for url in endpoints:
                try:
                    async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=10.0) as client:
                        resp = await client.get(url, headers=hdrs)
                        if resp.status_code == 200:
                            data = resp.json()
                            ch_id = str(data.get("id") or data.get("user_id") or data.get("channel_id") or "")
                            chatroom = data.get("chatroom", {})
                            cr_id = str(chatroom.get("id") or "") if isinstance(chatroom, dict) else ""
                            if not cr_id:
                                cr_id = str(data.get("chatroom_id") or "")

                            if cr_id:
                                self._chatroom_id = cr_id
                            if ch_id:
                                self._channel_id = ch_id

                            if self._chatroom_id and self._channel_id:
                                logger.info(f"Kick Chat: Точные ID получены -> Chatroom ID: {self._chatroom_id}, Channel ID: {self._channel_id} для #{slug}")
                                return self._chatroom_id, self._channel_id
                        else:
                            # Раньше не-200 ответы (403 от Cloudflare, 401 просроченной
                            # куки и т.п.) вообще никак не логировались — по логам было
                            # невозможно понять, ПОЧЕМУ резолв chatroom_id проваливается
                            # и падает в резервный (неточный) вариант ниже.
                            snippet = resp.text[:150].replace("\n", " ")
                            logger.debug(f"Kick Chat: resolve ID {url} -> HTTP {resp.status_code}: {snippet!r}")
                except Exception as e:
                    logger.debug(f"Kick Chat: ошибка получения ID из {url}: {e!r}")

        # 2. Фолбэк через /api/v1/user профиля
        for hdrs in headers_list:
            try:
                async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=10.0) as client:
                    resp = await client.get("https://kick.com/api/v1/user", headers=hdrs)
                    if resp.status_code == 200:
                        data = resp.json()
                        st_ch = data.get("streamer_channel", {})
                        if isinstance(st_ch, dict):
                            ch_id = str(st_ch.get("id") or "")
                            chatroom = st_ch.get("chatroom", {})
                            cr_id = str(chatroom.get("id") or "") if isinstance(chatroom, dict) else ""
                            if ch_id:
                                self._channel_id = ch_id
                                self._chatroom_id = cr_id or ch_id
                                logger.info(f"Kick Chat: ID извлечены из профиля /user -> Chatroom ID: {self._chatroom_id}, Channel ID: {self._channel_id}")
                                return self._chatroom_id, self._channel_id
                    else:
                        snippet = resp.text[:150].replace("\n", " ")
                        logger.debug(f"Kick Chat: resolve ID /api/v1/user -> HTTP {resp.status_code}: {snippet!r}")
            except Exception as e:
                logger.debug(f"Kick Chat: ошибка получения ID из /api/v1/user: {e!r}")

        # 3. Последний резерв: broadcaster_id, полученный при официальной OAuth-авторизации.
        #    Это не гарантированно совпадает с реальным chatroom_id, но даёт шанс
        #    подписаться на Pusher-канал, если веб-эндпоинты Kick недоступны из-за Cloudflare.
        fallback_id = self.plugin.broadcaster_id
        if fallback_id:
            logger.warning(
                "Kick Chat: не удалось получить точный chatroom_id через API kick.com "
                f"(вероятно, блокировка Cloudflare без cookie-сессии). Пробуем broadcaster_id={fallback_id} "
                "как запасной вариант — для надёжного приёма чата рекомендуется авторизация через Cookie."
            )
            self._channel_id = fallback_id
            self._chatroom_id = fallback_id
            return self._chatroom_id, self._channel_id

        return "", ""

    async def _fetch_initial_chat_history(self, channel_slug: str, channel_id: str):
        """Подгрузка недавних сообщений из истории чата Kick по данным из HAR."""
        endpoints = [
            f"https://web.kick.com/api/v1/chat/{channel_id}/history",
            f"https://kick.com/api/v2/channels/{channel_slug}/messages",
            f"https://kick.com/api/v2/chatrooms/{self._chatroom_id}/messages"
        ]
        headers_list = [self.plugin.chat_headers, self.plugin.public_headers]

        for hdrs in headers_list:
            for url in endpoints:
                if not url or (url.endswith("/history") and not channel_id):
                    continue
                try:
                    async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=10.0) as client:
                        resp = await client.get(url, headers=hdrs)
                        if resp.status_code == 200:
                            data = resp.json()
                            messages = []
                            if isinstance(data, dict):
                                messages = (
                                    data.get("data", {}).get("messages", []) or
                                    data.get("messages", []) or
                                    data.get("data", [])
                                )
                            elif isinstance(data, list):
                                messages = data

                            if isinstance(messages, list) and messages:
                                # "Историческими" помечаем только сообщения самой первой
                                # подгрузки за время жизни клиента. При последующих
                                # реконнектах тот же запрос используется для докачки
                                # live-сообщений, пришедших во время разрыва соединения —
                                # их нужно обработать как обычные, а не как "старые".
                                is_history = not self._history_loaded_once
                                self._history_loaded_once = True

                                for msg_item in reversed(messages):
                                    self._handle_chat_message_event(msg_item, is_history=is_history)
                                logger.info(f"Kick Chat: Загружена история чата ({len(messages)} сообщ.).")
                                return
                except Exception as e:
                    logger.debug(f"Kick Chat: ошибка загрузки истории чата из {url}: {e!r}")

    async def _send_via_official_api(self, text: str, reply_parent_msg_id: str = None) -> bool:
        """Отправка через официальный Kick API (api.kick.com) — не защищён Cloudflare,
        не требует resolve chatroom_id/channel_id, работает с OAuth Bearer-токеном
        (нужен scope chat:write) и broadcaster_id, сохранённым при авторизации."""
        broadcaster_id = self.plugin.broadcaster_id
        raw_token = self.plugin.chat_token

        if not broadcaster_id or not raw_token or self.plugin.chat_is_unofficial:
            return False

        bearer_header = raw_token if raw_token.lower().startswith("bearer ") else f"Bearer {raw_token}"
        payload = {
            "broadcaster_user_id": int(broadcaster_id),
            "content": text,
            "type": "user",
        }
        if reply_parent_msg_id:
            payload["reply_to_message_id"] = str(reply_parent_msg_id)

        try:
            async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=10.0) as client:
                resp = await client.post(
                    "https://api.kick.com/public/v1/chat",
                    headers={
                        "Authorization": bearer_header,
                        "Content-Type": "application/json",
                        "Accept": "application/json",
                    },
                    json=payload,
                )
                if resp.status_code in (200, 201):
                    data = resp.json().get("data", {})
                    if data.get("is_sent", True):
                        self.plugin._sent_messages_cache.append(text)
                        if len(self.plugin._sent_messages_cache) > 20:
                            self.plugin._sent_messages_cache.pop(0)
                        logger.info("Kick Chat: сообщение успешно отправлено (Official API).")
                        return True
                    logger.warning(f"Kick Official API: сообщение не отправлено — {data}")
                    return False
                else:
                    logger.warning(f"Kick Official API ошибка отправки (HTTP {resp.status_code}): {resp.text[:200]}")
        except Exception as e:
            logger.error(f"Kick Official API: исключение при отправке: {e!r}")

        return False

    async def send_message(self, text: str, reply_parent_msg_id: str = None) -> bool:
        # Перед отправкой ОБЯЗАТЕЛЬНО убеждаемся, что OAuth-токен пользователя ещё
        # действителен (get_status() это уже делал, а send_message() — нет, из-за
        # чего сообщение уходило со протухшим access_token и Kick отвечал 401
        # Unauthorized на Official API, после чего срабатывали Cloudflare-заблокированные
        # веб-фолбэки и отправка полностью проваливалась).
        await self.plugin._ensure_user_token_valid()

        raw_token = self.plugin.chat_token
        cookie_token = self.plugin.chat_cookie_token

        if not raw_token and not cookie_token:
            logger.warning("Kick Chat: Нет токена или кук для отправки сообщения.")
            return False

        # 0. Официальный API (приоритетный путь для OAuth-токенов без user cookies —
        #    не требует resolve chatroom_id и не блокируется Cloudflare).
        if await self._send_via_official_api(text, reply_parent_msg_id):
            return True

        chatroom_id, channel_id = await self._resolve_channel_ids()
        if not chatroom_id and not channel_id:
            logger.warning("Kick Chat: Не удалось определить ID канала или комнаты.")
            return False

        target_chatroom = chatroom_id or channel_id
        target_broadcaster = channel_id or chatroom_id

        clean_token = (raw_token or cookie_token).strip()
        bearer_header = clean_token if clean_token.lower().startswith("bearer ") else f"Bearer {clean_token}"

        # 1. Отправка через Web API v2 / v1 с Cookie и X-XSRF-TOKEN
        if cookie_token:
            xsrf_raw = token_parser.extract_cookie(cookie_token, "XSRF-TOKEN")
            xsrf_clean = urllib.parse.unquote(urllib.parse.unquote(xsrf_raw)).strip('"').strip("'") if xsrf_raw else ""

            headers = {
                "Cookie": cookie_token,
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
                "Origin": "https://kick.com",
                "Referer": f"https://kick.com/popout/{self.plugin.channel_slug}/chat",
                "x-app-platform": "web"
            }
            if xsrf_clean:
                headers["X-XSRF-TOKEN"] = xsrf_clean

            if raw_token:
                headers["Authorization"] = bearer_header

            payload = {
                "content": text,
                "type": "message",
                "message_ref": str(int(time.time() * 1000))
            }
            if reply_parent_msg_id:
                payload["reply_to_message_id"] = str(reply_parent_msg_id)

            endpoints = [
                f"https://kick.com/api/v2/messages/send/{target_chatroom}",
                f"https://web.kick.com/api/v1/chat/{target_broadcaster}/messages",
                f"https://kick.com/api/v1/channels/{target_chatroom}/chat"
            ]

            for url in endpoints:
                try:
                    async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=10.0) as client:
                        resp = await client.post(url, headers=headers, json=payload)
                        if resp.status_code in (200, 201):
                            ok, reason = _kick_send_response_ok(resp)
                            if ok:
                                self.plugin._sent_messages_cache.append(text)
                                if len(self.plugin._sent_messages_cache) > 20:
                                    self.plugin._sent_messages_cache.pop(0)
                                logger.info(f"Kick Chat: сообщение успешно отправлено ({url}).")
                                return True
                            else:
                                logger.warning(
                                    f"Kick Web API ({url}): HTTP {resp.status_code}, но сервер сообщил об ошибке "
                                    f"({reason}) — сообщение НЕ доставлено, несмотря на успешный статус-код."
                                )
                        else:
                            logger.debug(f"Kick Web API error ({url}, HTTP {resp.status_code}): {resp.text[:150]}")
                except Exception as e:
                    logger.debug(f"Kick Web API exception ({url}): {e!r}")

        # 2. Попытка через чистый Bearer токен
        try:
            async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=10.0) as client:
                headers = {
                    "Authorization": bearer_header,
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
                    "Origin": "https://kick.com",
                    "Referer": f"https://kick.com/popout/{self.plugin.channel_slug}/chat",
                    "x-app-platform": "web"
                }
                payload = {
                    "content": text,
                    "type": "message",
                    "message_ref": str(int(time.time() * 1000))
                }
                if reply_parent_msg_id:
                    payload["reply_to_message_id"] = str(reply_parent_msg_id)

                resp = await client.post(
                    f"https://kick.com/api/v2/messages/send/{target_chatroom}",
                    headers=headers,
                    json=payload
                )
                if resp.status_code in (200, 201):
                    ok, reason = _kick_send_response_ok(resp)
                    if ok:
                        self.plugin._sent_messages_cache.append(text)
                        if len(self.plugin._sent_messages_cache) > 20:
                            self.plugin._sent_messages_cache.pop(0)
                        logger.info("Kick Chat: сообщение успешно отправлено (Bearer Mode).")
                        return True
                    else:
                        logger.warning(
                            f"Kick Chat (Bearer Mode): HTTP {resp.status_code}, но сервер сообщил об ошибке "
                            f"({reason}) — сообщение НЕ доставлено, несмотря на успешный статус-код."
                        )
                else:
                    logger.error(f"Kick Chat: ошибка отправки (HTTP {resp.status_code}): {resp.text[:150]}")
        except Exception as e:
            logger.error(f"Kick Chat: исключение при отправке: {e!r}")

        return False

    async def _ping_loop(self, ws):
        while self._chat_running and ws:
            try:
                await asyncio.sleep(20)
                if ws:
                    await ws.send(json.dumps({"event": "pusher:ping", "data": {}}))
            except asyncio.CancelledError:
                break
            except Exception:
                break

    async def _websocket_loop(self):
        backoff = ReconnectBackoff(initial=5, max_backoff=120, label="Kick Chat")

        while self._chat_running:
            try:
                slug = await self.plugin._fetch_user_login()
                if not slug:
                    await asyncio.sleep(5)
                    continue

                chatroom_id, channel_id = await self._resolve_channel_ids()
                if not chatroom_id and not channel_id:
                    await asyncio.sleep(10)
                    continue

                asyncio.create_task(self._preload_channel_emotes(slug))
                asyncio.create_task(self._fetch_initial_chat_history(slug, channel_id))

                ssl_context = ssl.create_default_context()
                url = f"wss://ws-us2.pusher.com/app/{PUSHER_APP_KEY}?protocol=7&client=js&version=8.5.0&flash=false"

                ws_headers = self.plugin.public_headers.copy()
                sig = inspect.signature(websockets.connect)
                connect_kwargs = {}
                if "additional_headers" in sig.parameters:
                    connect_kwargs["additional_headers"] = ws_headers
                else:
                    connect_kwargs["extra_headers"] = ws_headers

                proxy = http_client.get_proxy_settings(self.plugin.instance_id)
                if proxy:
                    sock = await asyncio.get_running_loop().run_in_executor(
                        None, http_client.connect_via_proxy_sync, "ws-us2.pusher.com", 443, proxy
                    )
                    ws = await http_client.ws_connect_owned_sock(
                        sock,
                        url,
                        ssl=ssl_context,
                        server_hostname="ws-us2.pusher.com",
                        ping_interval=None,
                        ping_timeout=None,
                        **connect_kwargs
                    )
                else:
                    ws = await websockets.connect(
                        url,
                        ssl=ssl_context,
                        ping_interval=None,
                        ping_timeout=None,
                        **connect_kwargs
                    )

                self._ws = ws
                backoff.reset()
                self._ping_task = asyncio.create_task(self._ping_loop(ws))

                async for raw_message in ws:
                    if not self._chat_running:
                        break

                    data = json.loads(raw_message)
                    event = data.get("event")

                    if event == "pusher:connection_established":
                        channels_to_sub = list(set([
                            f"chatrooms.{chatroom_id}.v2" if chatroom_id else "",
                            f"chatrooms.{channel_id}.v2" if channel_id else "",
                            f"chatrooms.{chatroom_id}" if chatroom_id else "",
                            f"chatrooms.{channel_id}" if channel_id else "",
                            f"chatroom_{chatroom_id}" if chatroom_id else "",
                            f"chatroom_{channel_id}" if channel_id else ""
                        ]))
                        for ch_name in channels_to_sub:
                            if not ch_name or ch_name.endswith(".") or ch_name.endswith("_"):
                                continue
                            sub_payload = {
                                "event": "pusher:subscribe",
                                "data": {
                                    "auth": "",
                                    "channel": ch_name
                                }
                            }
                            await ws.send(json.dumps(sub_payload))

                        logger.info(f"Kick Chat: Успешная подписка на Pusher каналы {channels_to_sub} для #{slug}!")

                        from app.core.service_container import container
                        bus = container.get("event_bus")
                        if bus:
                            bus.emit("chat.history_loaded", {"platform": self.plugin.instance_id})

                    elif event == "pusher:ping":
                        await ws.send(json.dumps({"event": "pusher:pong", "data": {}}))

                    elif event and "ChatMessage" in event:
                        self._handle_chat_message_event(data.get("data"))

            except asyncio.CancelledError:
                break
            except Exception as e:
                err_text = "Таймаут соединения" if "Timeout" in type(e).__name__ or "Connect" in type(e).__name__ else f"{e!r}"
                logger.error(f"Kick Chat: сбой сокета: {err_text}. Реконнект через {backoff.current}с...")
                await backoff.wait()
            finally:
                if self._ping_task:
                    self._ping_task.cancel()
                    self._ping_task = None
                if self._ws is not None:
                    try:
                        await self._ws.close()
                    except Exception:
                        pass
                self._ws = None

    def _handle_chat_message_event(self, raw_data, is_history: bool = False):
        if not raw_data:
            return

        try:
            # record raw payload
            try:
                raw_log.write_raw("kick", raw_data, event="ws_message", redact=True)
            except Exception:
                pass

            if isinstance(raw_data, str):
                msg_obj = json.loads(raw_data)
            else:
                msg_obj = raw_data

            msg_id = str(msg_obj.get("id") or f"kick_{int(time.time() * 1000)}")
            if msg_id in self._processed_msg_ids:
                return

            self._processed_msg_ids[msg_id] = True
            if len(self._processed_msg_ids) > self._max_processed_ids:
                self._processed_msg_ids.popitem(last=False)

            content = msg_obj.get("content", "").strip()
            if not content:
                return

            content = _replace_kick_emotes(content, self._extra_emotes)

            sender = msg_obj.get("sender", {})
            user_id = str(sender.get("id") or "")
            username = sender.get("username") or sender.get("slug") or "User"

            identity = sender.get("identity", {})
            raw_badges = identity.get("badges", [])

            badges_list = []
            is_owner = False
            is_mod = False

            if isinstance(raw_badges, list):
                for b in raw_badges:
                    if isinstance(b, dict):
                        b_type = b.get("type", "").lower()
                        if b_type in ("broadcaster", "owner"):
                            is_owner = True
                            badges_list.append("owner")
                        elif b_type in ("moderator", "mod"):
                            is_mod = True
                            badges_list.append("moderator")
                        elif b_type in ("subscriber", "sub"):
                            badges_list.append("subscriber")

            if is_owner:
                is_mod = True

            # Отфильтровываем собственное отправленное из приложения сообщение
            if is_owner and content in self.plugin._sent_messages_cache:
                self.plugin._sent_messages_cache.remove(content)
                logger.debug(f"Kick Chat: Отфильтровано собственное дублирующее сообщение: '{content}'")
                return

            author = ChatAuthor(
                id=user_id,
                name=username,
                is_mod=is_mod,
                is_owner=is_owner,
                is_sub="subscriber" in badges_list,
                badges=badges_list
            )

            created_at = msg_obj.get("created_at") or msg_obj.get("timestamp")
            if created_at:
                try:
                    if isinstance(created_at, (int, float)):
                        timestamp = int(created_at * 1000) if created_at < 10000000000 else int(created_at)
                    else:
                        dt = datetime.fromisoformat(str(created_at).replace("Z", "+00:00"))
                        timestamp = int(dt.timestamp() * 1000)
                except Exception:
                    timestamp = int(time.time() * 1000)
            else:
                timestamp = int(time.time() * 1000)

            chat_msg = ChatMessage(
                id=msg_id,
                platform=self.plugin.instance_id,
                author=author,
                text=content,
                timestamp=timestamp,
                is_history=is_history
            )

            from app.core.service_container import container
            bus = container.get("event_bus")
            if bus:
                bus.emit("chat.message_received", chat_msg.to_dict())

        except Exception as e:
            logger.error(f"Kick Chat: ошибка разбора ChatMessageEvent: {e!r}")
