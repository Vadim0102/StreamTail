import asyncio
import ssl
import time
import random
import re
from collections import OrderedDict
from app.core.schemas import ChatMessage, ChatAuthor
from app.utils import http_client
from app.utils.log_redact import redact_proxy_url
from app.utils.logger import logger
from app.utils import raw_log
from app.utils.emotes import build_emote_img, replace_emote_words

from app.core import __version__ as version


def _replace_twitch_emotes(text: str, emotes_tag: str, extra_emotes_map: dict = None) -> str:
    if not text:
        return text

    # 1. Замена официальных эмодзи Twitch по IRC-тегу emotes (пример: 25:0-4,12-16/1902:6-10)
    if emotes_tag:
        replacements = []
        try:
            for emote_group in emotes_tag.split("/"):
                if ":" in emote_group:
                    e_id, positions = emote_group.split(":", 1)
                    for pos in positions.split(","):
                        if "-" in pos:
                            s_str, e_str = pos.split("-", 1)
                            start, end = int(s_str), int(e_str)
                            replacements.append((start, end, e_id))

            # Сортируем позиции по убыванию начального индекса, чтобы замена не сдвигала символы
            replacements.sort(key=lambda x: x[0], reverse=True)

            for start, end, e_id in replacements:
                if 0 <= start <= end < len(text):
                    emote_code = text[start:end + 1]
                    e_url = f"https://static-cdn.jtvnw.net/emoticons/v2/{e_id}/default/dark/2.0"
                    img_tag = build_emote_img(e_url, emote_code)
                    text = text[:start] + img_tag + text[end + 1:]
        except Exception as e:
            logger.debug(f"Twitch Chat: ошибка разбора IRC emotes tag: {e!r}")

    # 2. Замена кастомных и глобальных смайлов (7TV / BetterTTV / FrankerFaceZ)
    if extra_emotes_map:
        # Уже вставленные <img> функция не трогает (раньше текст резался по пробелам и ломал теги)
        text = replace_emote_words(text, extra_emotes_map)

    return text


class TwitchIRCClient:
    def __init__(self, plugin):
        self.plugin = plugin
        self._chat_task = None
        self._chat_running = False
        self._writer = None
        self._sent_echoes = []
        self._auth_user_login = ""
        self._extra_emotes = {}
        self._history_loaded_once = False
        # Дедуп по msg_id (общий для live-сообщений и подгрузки истории). Без
        # него каждый реконнект IRC заново озвучивал/показывал последние ~50
        # сообщений канала, потому что recent-messages.robotty.de всегда
        # отдаёт один и тот же "хвост" чата целиком, а не только сообщения,
        # пропущенные во время разрыва соединения.
        self._processed_msg_ids = OrderedDict()
        self._max_processed_ids = 1000

    def register_sent_echo(self, echo_id: str, text: str):
        self._sent_echoes.append({
            "id": echo_id,
            "text": text,
            "timestamp": time.monotonic(),
        })
        self._sent_echoes = self._sent_echoes[-100:]

    def _consume_sent_echo(self, message: ChatMessage) -> str | None:
        now = time.monotonic()
        self._sent_echoes = [
            echo for echo in self._sent_echoes
            if now - echo["timestamp"] <= 30
        ]
        if not self._auth_user_login or message.author.name.lower() != self._auth_user_login.lower():
            return None
        message_text = re.sub(
            r'<img[^>]*\balt=":([^"]+):"[^>]*>',
            r"\1",
            message.text,
        )
        for index, echo in enumerate(self._sent_echoes):
            if echo["text"] == message_text:
                return self._sent_echoes.pop(index)["id"]
        return None

    async def start(self):
        if self._chat_running:
            return
        self._chat_running = True
        self._chat_task = asyncio.create_task(self._irc_loop())
        logger.info("Twitch Chat IRC: запущен фоновый сокет-слушатель.")

    async def stop(self):
        self._chat_running = False
        if self._writer:
            try:
                self._writer.close()
                await self._writer.wait_closed()
            except Exception:
                pass
            self._writer = None
        if self._chat_task:
            self._chat_task.cancel()
            self._chat_task = None
        logger.info("Twitch Chat IRC: сокет-слушатель остановлен.")

    async def _preload_all_emotes(self, channel_login: str):
        """Параллельно загружает наборы 7TV, BetterTTV и FrankerFaceZ через asyncio.gather."""
        if not channel_login:
            return

        async def fetch_7tv_global(client):
            try:
                resp = await client.get("https://7tv.io/v3/emote-sets/global")
                if resp.status_code == 200:
                    for e in resp.json().get("emotes", []):
                        if isinstance(e, dict) and e.get("name") and e.get("id"):
                            self._extra_emotes[e["name"]] = f"https://cdn.7tv.app/emote/{e['id']}/2x.webp"
            except Exception as e:
                logger.debug(f"7TV Global API: {e!r}")

        async def fetch_7tv_channel(client):
            try:
                resp = await client.get(f"https://7tv.io/v3/users/twitch/{channel_login}")
                if resp.status_code == 200:
                    for e in resp.json().get("emote_set", {}).get("emotes", []):
                        if isinstance(e, dict) and e.get("name") and e.get("id"):
                            self._extra_emotes[e["name"]] = f"https://cdn.7tv.app/emote/{e['id']}/2x.webp"
            except Exception as e:
                logger.debug(f"7TV Channel API: {e!r}")

        async def fetch_bttv(client):
            try:
                g_resp = await client.get("https://api.betterttv.net/3/cached/emotes/global")
                if g_resp.status_code == 200:
                    for e in g_resp.json():
                        if isinstance(e, dict) and e.get("code") and e.get("id"):
                            self._extra_emotes[e["code"]] = f"https://cdn.betterttv.net/emote/{e['id']}/2x.webp"

                c_resp = await client.get(f"https://api.betterttv.net/3/cached/users/twitch/{channel_login}")
                if c_resp.status_code == 200:
                    c_data = c_resp.json()
                    if isinstance(c_data, dict):
                        for e in c_data.get("channelEmotes", []) + c_data.get("sharedEmotes", []):
                            if isinstance(e, dict) and e.get("code") and e.get("id"):
                                self._extra_emotes[e["code"]] = f"https://cdn.betterttv.net/emote/{e['id']}/2x.webp"
            except Exception as e:
                logger.debug(f"BTTV API: {e!r}")

        async def fetch_ffz(client):
            try:
                resp = await client.get(f"https://api.frankerfacez.com/v1/room/{channel_login}")
                if resp.status_code == 200:
                    for _, s_data in resp.json().get("sets", {}).items():
                        for e in s_data.get("emoticons", []):
                            if isinstance(e, dict) and e.get("name"):
                                url_str = e.get("urls", {}).get("2") or e.get("urls", {}).get("1") or ""
                                if url_str:
                                    if url_str.startswith("//"):
                                        url_str = "https:" + url_str
                                    self._extra_emotes[e["name"]] = url_str
            except Exception as e:
                logger.debug(f"FFZ API: {e!r}")

        try:
            # Таймаут увеличен с 8 до 15с: при работе через socks5-прокси (см. лог)
            # запросы к FFZ/BTTV/7TV стабильно не укладывались в 8с и падали с
            # ConnectError/ConnectTimeout при каждом реконнекте.
            async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=15.0) as client:
                # Все 4 источника кастомных смайлов запрашиваются одновременно!
                await asyncio.gather(
                    fetch_7tv_global(client),
                    fetch_7tv_channel(client),
                    fetch_bttv(client),
                    fetch_ffz(client),
                    return_exceptions=True
                )
                logger.info(f"Twitch Chat: Успешно загружено {len(self._extra_emotes)} кастомных смайлов.")
        except Exception as e:
            logger.debug(f"Twitch Chat: Ошибка предзагрузки смайлов: {e!r}")

    async def send_message(self, text: str, reply_parent_msg_id: str = None) -> bool:
        if self._writer and self._chat_running:
            try:
                target_channel = self.plugin.channel_slug or await self.plugin._fetch_auth_user_login()
                # Защита от IRC-инъекции: любые \r/\n в данных дали бы вторую команду протокола
                clean_text = re.sub(r"[\r\n\x00]+", " ", str(text or "")).strip()
                clean_channel = re.sub(r"[^a-zA-Z0-9_]", "", str(target_channel or "")).lower()
                clean_reply_id = re.sub(r"[^a-zA-Z0-9\-_]", "", str(reply_parent_msg_id or ""))
                if not clean_text or not clean_channel:
                    return False
                if clean_reply_id:
                    self._writer.write(
                        f"@reply-parent-msg-id={clean_reply_id} PRIVMSG #{clean_channel} :{clean_text}\r\n".encode())
                else:
                    self._writer.write(f"PRIVMSG #{clean_channel} :{clean_text}\r\n".encode())
                await self._writer.drain()
                return True
            except Exception as e:
                logger.error(f"Twitch Chat IRC: ошибка отправки: {e!r}")
        return False

    async def _irc_loop(self):
        backoff = 5

        while self._chat_running:
            reader, writer = None, None
            try:
                target_channel = self.plugin.channel_slug
                if not target_channel:
                    target_channel = await self.plugin._fetch_auth_user_login()

                if not target_channel:
                    await asyncio.sleep(5)
                    continue

                asyncio.create_task(self._preload_all_emotes(target_channel))

                auth_user = ""
                if self.plugin.token:
                    await self.plugin._ensure_token_valid()
                    auth_user = await self.plugin._fetch_auth_user_login()
                self._auth_user_login = auth_user

                if not auth_user or not self.plugin.token:
                    auth_user = f"justinfan{random.randint(10000, 99999)}"

                logger.info(f"Twitch Chat IRC: Подключение к #{target_channel} (NICK: {auth_user})...")
                ssl_context = ssl.create_default_context()

                proxy = http_client.get_proxy_settings(self.plugin.instance_id)
                if proxy:
                    logger.debug(f"Twitch Chat IRC: Чат маршрутизируется через прокси-сервер {redact_proxy_url(proxy)}")
                    reader, writer = await http_client.open_proxied_connection(
                        "irc.chat.twitch.tv", 6697, proxy_url=proxy, ssl_context=ssl_context
                    )
                else:
                    reader, writer = await asyncio.open_connection("irc.chat.twitch.tv", 6697, ssl=ssl_context)

                self._writer = writer
                backoff = 5

                writer.write("CAP REQ :twitch.tv/tags twitch.tv/commands twitch.tv/membership\r\n".encode())
                if self.plugin.token and not auth_user.startswith("justinfan"):
                    writer.write(f"PASS oauth:{self.plugin.token}\r\n".encode())
                writer.write(f"NICK {auth_user}\r\n".encode())
                await writer.drain()

                await asyncio.sleep(0.3)
                writer.write(f"JOIN #{target_channel}\r\n".encode())
                await writer.drain()

                logger.info(f"Twitch Chat IRC: авторизация в сокете выполнена (канал #{target_channel}).")

                asyncio.create_task(self._fetch_and_load_chat_history(target_channel))

                while self._chat_running:
                    line_bytes = await reader.readline()
                    if not line_bytes:
                        break

                    line = line_bytes.decode("utf-8", errors="ignore").strip()

                    # write maximally raw IRC line into raw logs (best-effort)
                    try:
                        raw_log.write_raw("twitch", {"irc_line": line}, event="irc_line")
                    except Exception:
                        pass

                    if line.startswith("PING"):
                        writer.write("PONG :tmi.twitch.tv\r\n".encode())
                        await writer.drain()
                        continue

                    self._parse_line(line, target_channel)

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Twitch Chat IRC: ошибка сокета: {e!r}. Реконнект через {backoff}с...")
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 120)
            finally:
                if writer:
                    try:
                        writer.close()
                    except Exception:
                        pass

    def _parse_line(self, line: str, login: str):
        from app.core.service_container import container
        bus = container.get("event_bus")
        if not bus:
            return

        if "USERSTATE" in line and "GLOBALUSERSTATE" not in line:
            return

        elif "CLEARMSG" in line:
            try:
                tag_str = line.split(" ", 1)[0][1:]
                tags = dict(item.split("=", 1) for item in tag_str.split(";") if "=" in item)
                target_msg_id = tags.get("target-msg-id")
                if target_msg_id:
                    bus.emit("chat.message_deleted", {"platform": self.plugin.instance_id, "msg_id": target_msg_id})
            except Exception:
                pass

        elif "CLEARCHAT" in line:
            try:
                parts = line.split(" :", 1)
                if len(parts) >= 2:
                    target_user = parts[1].strip()
                    if target_user:
                        bus.emit("chat.user_banned", {"platform": self.plugin.instance_id, "username": target_user})
            except Exception:
                pass

        elif " USERNOTICE " in line:
            msg = self._parse_usernotice(line, login)
            if msg:
                payload = msg.to_dict()
                payload["hide_from_overlay"] = True
                bus.emit("chat.message_received", payload)

        elif "PRIVMSG" in line:
            msg = self._parse_irc_message(line, login)
            if msg:
                echo_id = self._consume_sent_echo(msg)
                if echo_id:
                    if msg.id:
                        bus.emit("chat.message_id_updated", {
                            "platform": self.plugin.instance_id,
                            "old_id": echo_id,
                            "new_id": msg.id,
                        })
                    return
                if msg.id:
                    self._processed_msg_ids[msg.id] = True
                    if len(self._processed_msg_ids) > self._max_processed_ids:
                        self._processed_msg_ids.popitem(last=False)
                bus.emit("chat.message_received", msg.to_dict())

    def _parse_usernotice(self, line: str, channel_login: str) -> ChatMessage | None:
        try:
            if not line.startswith("@"):
                return None
            tag_part, rest = line[1:].split(" ", 1)
            tags = {}
            for item in tag_part.split(";"):
                if "=" in item:
                    key, value = item.split("=", 1)
                    tags[key] = value

            event_type = tags.get("msg-id", "")
            event_formats = {
                "sub": "подписался на канал",
                "resub": "продлил подписку",
                "subgift": "подарил подписку",
                "anonsubgift": "подарил подписку анонимно",
                "submysterygift": "подарил подписки сообществу",
                "raid": "провёл рейд",
                "unraid": "завершил рейд",
                "ritual": "выполнил ритуал",
                "bitsbadgetier": "получил значок за биты",
                "giftpaidupgrade": "получил подарочную подписку",
                "anongiftpaidupgrade": "получил подарочную подписку",
                "primepaidupgrade": "перешёл на платную подписку",
                "announcement": "опубликовал объявление",
                "communitypayforward": "передал подарочную подписку сообществу",
                "standardpayforward": "передал подарочную подписку",
            }
            if not event_type:
                return None

            display_name = tags.get("display-name") or tags.get("login") or ""
            if not display_name:
                prefix = rest.split(" USERNOTICE ", 1)[0].lstrip(":")
                display_name = prefix.split("!", 1)[0] if "!" in prefix else ""
                if display_name == "tmi.twitch.tv":
                    display_name = ""
                display_name = display_name or "Анонимный пользователь"

            description = event_formats.get(event_type, f"получил уведомление ({event_type})")
            message = f"{display_name} {description}"
            months = tags.get("msg-param-cumulative-months") or tags.get("msg-param-months")
            if event_type == "resub" and months:
                message += f" ({months} мес.)"
            if event_type in ("subgift", "anonsubgift"):
                recipient = tags.get("msg-param-recipient-display-name") or tags.get("msg-param-recipient-user-name")
                if recipient:
                    message += f" для {recipient}"
            if event_type == "raid":
                viewers = tags.get("msg-param-viewerCount")
                if viewers:
                    message += f" ({viewers} зрителей)"
            if event_type == "bitsbadgetier":
                bits = tags.get("msg-param-threshold")
                if bits:
                    message += f" ({bits} бит)"

            body = rest.split(" USERNOTICE ", 1)[-1].split(" :", 1)
            if len(body) == 2 and body[1].strip():
                message += f": {_replace_twitch_emotes(body[1].strip(), tags.get('emotes', ''), self._extra_emotes)}"

            sent_at = tags.get("tmi-sent-ts", "")
            timestamp = int(sent_at) if sent_at.isdigit() else int(time.time() * 1000)
            msg_id = tags.get("id") or f"twitch_event_{event_type}_{timestamp}"
            raw_badges = tags.get("badges", "")
            is_owner = "broadcaster" in raw_badges
            is_mod = tags.get("mod") == "1" or is_owner
            author = ChatAuthor(
                id=tags.get("user-id", ""),
                name=display_name,
                is_mod=is_mod,
                is_owner=is_owner,
                badges=["owner"] if is_owner else (["moderator"] if is_mod else []),
            )
            msg = ChatMessage(
                id=msg_id,
                platform=self.plugin.instance_id,
                author=author,
                text=message,
                timestamp=timestamp,
            )
            msg.is_event = True
            msg.event_type = event_type
            return msg
        except (ValueError, TypeError) as e:
            logger.debug(f"Twitch Chat: ошибка разбора USERNOTICE: {e!r}")
            return None

    def _parse_irc_message(self, line: str, channel_login: str, is_history: bool = False) -> ChatMessage | None:
        try:
            if " PRIVMSG " not in line:
                return None

            tags = {}
            if line.startswith("@"):
                tag_part, rest = line[1:].split(" ", 1)
                for item in tag_part.split(";"):
                    if "=" in item:
                        k, v = item.split("=", 1)
                        tags[k] = v
            else:
                rest = line

            prefix_and_msg = rest.split(" PRIVMSG ", 1)
            if len(prefix_and_msg) < 2:
                return None
            prefix_part = prefix_and_msg[0]
            msg_part = prefix_and_msg[1]

            msg_id = tags.get("id", "")

            display_name = tags.get("display-name")
            if not display_name:
                nick = prefix_part
                if nick.startswith(":"):
                    nick = nick[1:]
                if "!" in nick:
                    nick = nick.split("!", 1)[0]
                display_name = nick

            user_id = tags.get("user-id", "")

            chan_and_text = msg_part.split(" :", 1)
            if len(chan_and_text) == 2:
                message_text = chan_and_text[1]
            else:
                message_text = msg_part.split(" ", 1)[1] if " " in msg_part else msg_part

            # Разбор официальных эмодзи Twitch + кастомных эмодзи (7TV, BTTV, FFZ)
            emotes_tag = tags.get("emotes", "")
            message_text = _replace_twitch_emotes(message_text, emotes_tag, self._extra_emotes)

            ts_raw = tags.get("tmi-sent-ts")
            try:
                timestamp = int(ts_raw) if ts_raw and ts_raw.isdigit() else int(time.time() * 1000)
            except Exception:
                timestamp = int(time.time() * 1000)

            is_mod = tags.get("mod") == "1"
            is_sub = tags.get("subscriber") == "1"
            badges_raw = tags.get("badges", "")
            is_owner = "broadcaster" in badges_raw or display_name.lower() == channel_login.lower()

            if is_owner:
                is_mod = True

            badges_list = []
            if is_owner:
                badges_list.append("owner")
            elif is_mod:
                badges_list.append("moderator")
            if is_sub:
                badges_list.append("subscriber")

            author = ChatAuthor(
                id=user_id,
                name=display_name,
                is_mod=is_mod,
                is_sub=is_sub,
                is_owner=is_owner,
                badges=badges_list
            )

            return ChatMessage(
                id=msg_id,
                platform=self.plugin.instance_id,
                author=author,
                text=message_text,
                timestamp=timestamp,
                is_history=is_history
            )
        except Exception as e:
            logger.debug(f"Ошибка парсинга Twitch сообщения: {e!r}")
            return None

    async def _fetch_and_load_chat_history(self, channel_login: str):
        try:
            request_started_ms = int(time.time() * 1000)
            url = f"https://recent-messages.robotty.de/api/v2/recent-messages/{channel_login}"
            headers = {"User-Agent": f"StreamTail/{version}"}
            async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=15.0) as client:
                resp = await client.get(url, headers=headers, params={"limit": 50})
                if resp.status_code == 200:
                    data = resp.json()
                    messages = data.get("messages", [])

                    from app.core.service_container import container
                    bus = container.get("event_bus")
                    if not bus:
                        return

                    # ВАЖНО: recent-messages.robotty.de при КАЖДОМ запросе отдаёт
                    # последние ~50 сообщений канала целиком, а не только те, что
                    # пришли за время разрыва соединения. Раньше это помечалось
                    # историческим лишь при самой первой загрузке ("is_history =
                    # not self._history_loaded_once"), а при всех последующих
                    # реконнектах (обрывы IRC-сокета случаются часто — см. лог)
                    # те же самые ~50 сообщений заново публиковались как "живые".
                    # При повторной загрузке не проигрываем накопившийся за долгое
                    # отключение хвост как новые сообщения. Короткий разрыв всё ещё
                    # может восстановить сообщения, пришедшие в последние 30 секунд.
                    first_load = not self._history_loaded_once
                    self._history_loaded_once = True

                    for raw_line in messages:
                        msg = self._parse_irc_message(raw_line.strip(), channel_login, is_history=True)
                        if not msg:
                            continue

                        msg_id = msg.id or raw_line.strip()
                        if msg_id in self._processed_msg_ids:
                            continue
                        self._processed_msg_ids[msg_id] = True
                        if len(self._processed_msg_ids) > self._max_processed_ids:
                            self._processed_msg_ids.popitem(last=False)

                        if not first_load:
                            msg.is_history = msg.timestamp < request_started_ms - 30_000

                        bus.emit("chat.message_received", msg.to_dict())
        except Exception as e:
            logger.debug(f"Twitch Chat: не удалось получить историю чата: {e!r}")
        finally:
            from app.core.service_container import container
            bus = container.get("event_bus")
            if bus:
                bus.emit("chat.history_loaded", {"platform": self.plugin.instance_id})
