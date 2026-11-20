import asyncio
import re
import time
import tempfile
import os
from collections import OrderedDict
from app.utils.logger import logger
from app.utils.log_redact import redact
from app.utils.text_utils import is_chat_command

try:
    import edge_tts
    EDGE_TTS_AVAILABLE = True
except ImportError:
    edge_tts = None
    EDGE_TTS_AVAILABLE = False

try:
    from gtts import gTTS
    GOOGLE_TTS_AVAILABLE = True
except ImportError:
    gTTS = None
    GOOGLE_TTS_AVAILABLE = False

try:
    import sounddevice as sd
    import soundfile as sf
    AUDIO_AVAILABLE = True
except ImportError:
    sd = None
    sf = None
    AUDIO_AVAILABLE = False

TTS_AVAILABLE = AUDIO_AVAILABLE and (EDGE_TTS_AVAILABLE or GOOGLE_TTS_AVAILABLE)
TTS_PROVIDERS = ("edge", "google")

if not TTS_AVAILABLE:
    logger.warning(
        "TTSService: для озвучки установите sounddevice, soundfile и хотя бы один движок: edge-tts или gTTS."
    )


def get_output_audio_devices() -> list:
    devices = []
    if not AUDIO_AVAILABLE:
        return devices
    try:
        all_devs = sd.query_devices()
        for idx, dev in enumerate(all_devs):
            if dev.get("max_output_channels", 0) > 0:
                devices.append({
                    "id": idx,
                    "name": dev.get("name", f"Device {idx}")
                })
    except Exception as e:
        logger.debug(f"TTS: ошибка запроса аудиоустройств: {e!r}")
    return devices


def _is_transient_tts_error(error: Exception) -> bool:
    message = str(error)
    return (
        "NoAudioReceived" in type(error).__name__
        or type(error).__name__ in {
            "ClientConnectorError", "ServerTimeoutError", "ClientOSError",
            "ServerDisconnectedError",
        }
        or isinstance(error, (asyncio.TimeoutError, ConnectionError))
        or "ConnectionResetError" in message
        or "Cannot connect" in message
    )


class TTSService:
    # Вложенные квантификаторы вида (a+)+ / (a*)* / (a+)* — классический источник катастрофического
    # бэктрекинга; re из stdlib таймаута не имеет, поэтому такие шаблоны не исполняем вообще.
    _NESTED_QUANTIFIER_RE = re.compile(r"\((?:[^()\\]|\\.)*[+*](?:[^()\\]|\\.)*\)[+*{]")
    _regex_cache: dict = {}

    @classmethod
    def _compile_filter_regex(cls, pattern: str):
        if pattern in cls._regex_cache:
            return cls._regex_cache[pattern]
        compiled = None
        if len(pattern) > 200 or cls._NESTED_QUANTIFIER_RE.search(pattern):
            logger.warning("TTS: regex_filter отклонён как потенциально опасный (слишком длинный или с вложенными квантификаторами).")
        else:
            try:
                compiled = re.compile(pattern, re.IGNORECASE)
            except re.error as e:
                logger.warning(f"TTS: некорректный regex_filter: {e}")
        if len(cls._regex_cache) > 32:
            cls._regex_cache.clear()
        cls._regex_cache[pattern] = compiled
        return compiled

    def __init__(self, config: dict, event_bus):
        self.config = config.get("tts", {}) if isinstance(config, dict) else {}
        self.event_bus = event_bus
        self.queue = asyncio.Queue()
        self.running = False
        self.worker_task = None
        self.start_time_ms = int(time.time() * 1000)
        self.seen_texts = OrderedDict()

        self._skipped_history_count = 0
        self._history_log_timer = None

        if self.event_bus:
            self.event_bus.subscribe("chat.message_received", self.on_message_received)

    def start(self):
        if self.running or not TTS_AVAILABLE:
            return
        self.running = True
        self.start_time_ms = int(time.time() * 1000)
        self._skipped_history_count = 0
        self.worker_task = asyncio.create_task(self._tts_worker())
        logger.info("🔊 TTS Сервис озвучки чата запущен.")

    def stop(self):
        self.running = False
        if self._history_log_timer:
            self._history_log_timer.cancel()
            self._history_log_timer = None
        self.clear_queue()
        if AUDIO_AVAILABLE:
            try:
                sd.stop()
            except Exception:
                pass
        if self.worker_task and not self.worker_task.done():
            self.worker_task.cancel()
            self.worker_task = None
        logger.info("🔊 TTS Сервис остановлен.")

    def clear_queue(self):
        while not self.queue.empty():
            try:
                self.queue.get_nowait()
                self.queue.task_done()
            except Exception:
                break

        if AUDIO_AVAILABLE:
            try:
                sd.stop()
            except Exception as e:
                logger.debug(f"TTS: ошибка остановки sounddevice: {e!r}")

    def _schedule_history_summary(self):
        if self._history_log_timer is not None:
            self._history_log_timer.cancel()
        try:
            loop = asyncio.get_running_loop()
            self._history_log_timer = loop.call_later(1.0, self._flush_history_summary)
        except RuntimeError:
            pass

    def _flush_history_summary(self):
        self._history_log_timer = None
        if self._skipped_history_count > 0:
            logger.debug(f"TTS: Пропущено {self._skipped_history_count} исторических сообщений при старте чата.")
            self._skipped_history_count = 0

    async def on_message_received(self, data: dict):
        if not data or not isinstance(data, dict):
            return

        if not self.config.get("enabled", False) or not self.running:
            return
        if data.get("donation") and not getattr(self, "donations_config", {}).get("read_message", True):
            return

        # Игнорируем историю. Для защиты от clock drift порог старых сообщений расширен до 30 сек
        msg_ts = data.get("timestamp", 0)
        is_old = False
        if msg_ts and self.start_time_ms:
            is_old = (msg_ts < (self.start_time_ms - 30000))

        if data.get("is_history") or is_old:
            self._skipped_history_count += 1
            self._schedule_history_summary()
            return

        platform = str(data.get("platform", "")).lower()
        author_data = data.get("author", {})
        author_name = author_data.get("name", "Пользователь")
        raw_text = str(data.get("text", "")).strip()

        clean_text = re.sub(r'<img[^>]*>', '', raw_text)
        clean_text = re.sub(r'https?://\S+', '', clean_text)
        clean_text = re.sub(r'\s+', ' ', clean_text).strip()

        if not clean_text:
            return

        platform_type = platform.split("__", 1)[0]
        platforms_cfg = self.config.get("platforms", {})
        if not platforms_cfg.get(platform, platforms_cfg.get(platform_type, True)):
            return

        if self.config.get("skip_bots", True):
            clean_author = author_name.lstrip("@")
            lower_author = clean_author.lower()
            if any(b in lower_author for b in ("bot", "streamelements", "nightbot", "moobot", "wizebot", "fossabot")):
                logger.debug(f"TTS: пропущен бот по имени @{clean_author}")
                return
            badges = author_data.get("badges", [])
            if "bot" in badges:
                return

        command_prefixes = self.config.get("command_prefixes", "!./?$#")
        if self.config.get("skip_commands", True) and is_chat_command(clean_text, command_prefixes):
            logger.debug(f"TTS: пропущена чат-команда '{clean_text}' от {author_name}")
            return

        blacklist_raw = self.config.get("blacklisted_users", "")
        if blacklist_raw:
            blacklisted = [u.strip().lower() for u in blacklist_raw.split(",") if u.strip()]
            if author_name.lower() in blacklisted:
                return

        ignored_list = self.config.get("ignored_users", [])
        if isinstance(ignored_list, list):
            ignored_lower = [u.strip().lower() for u in ignored_list if u]
            if author_name.lower() in ignored_lower:
                logger.debug(f"TTS: пропущен пользователь @{author_name} (из списка игнорирования ПКМ)")
                return

        regex_pat = str(self.config.get("regex_filter", "") or "").strip()
        if regex_pat:
            compiled = self._compile_filter_regex(regex_pat)
            # Текст ограничиваем: даже «безопасный» шаблон не должен молотить мегабайты
            if compiled is not None and compiled.search(clean_text[:500]):
                return

        if self.config.get("skip_duplicates", True):
            cooldown = self.config.get("duplicate_cooldown", 15)
            now = time.time()
            clean_key = clean_text.lower()
            if clean_key in self.seen_texts:
                last_time = self.seen_texts[clean_key]
                if now - last_time < cooldown:
                    logger.debug(f"TTS: пропущен повтор сообщения '{clean_text}' от @{author_name}")
                    return
            self.seen_texts[clean_key] = now
            if len(self.seen_texts) > 200:
                self.seen_texts.popitem(last=False)

        # Безопасное форматирование шаблона речи независимо от фильтра дублей.
        if self.config.get("read_author", True):
            template = self.config.get("template", "{author} пишет: {text}")
            try:
                formatted_text = template.format(author=author_name, text=clean_text)
            except Exception:
                formatted_text = f"{author_name} пишет: {clean_text}"
        else:
            formatted_text = clean_text

        max_len = self.config.get("max_length", 150)
        if len(formatted_text) > max_len:
            formatted_text = formatted_text[:max_len] + "..."

        max_queue = self.config.get("max_queue", 10)
        if self.queue.qsize() >= max_queue:
            logger.debug(f"TTS: Очередь переполнена ({self.queue.qsize()}/{max_queue}). Сообщение пропущено.")
            return

        provider = self.config.get("platform_providers", {}).get(
            platform,
            self.config.get("platform_providers", {}).get(
                platform_type, self.config.get("provider", "edge")
            ),
        )
        if provider not in TTS_PROVIDERS:
            logger.warning(f"TTS: неизвестный движок {provider!r} для платформы {platform}; используется Edge TTS.")
            provider = "edge"
        voice = self.config.get("platform_voices", {}).get(
            platform,
            self.config.get("platform_voices", {}).get(
                platform_type,
                self.config.get("voice", "ru-RU-DmitryNeural" if provider == "edge" else "ru"),
            ),
        )
        await self.queue.put((formatted_text, provider, voice))

    async def speak_test(self, custom_settings: dict = None):
        cfg = custom_settings or self.config
        test_text = "Проверка озвучки чата StreamTail успешно выполнена."
        provider = cfg.get("provider", "edge")
        voice = cfg.get("voice", "ru-RU-DmitryNeural")
        rate = cfg.get("rate", "+0%")
        volume = cfg.get("volume", "+0%")
        audio_dev = cfg.get("audio_device", "По умолчанию")

        await self._play_speech(
            test_text,
            voice,
            rate,
            volume,
            audio_dev,
            proxy_url=cfg.get("proxy_url"),
            provider=provider,
        )

    async def _tts_worker(self):
        while self.running:
            try:
                queued_item = await self.queue.get()
            except asyncio.CancelledError:
                break

            try:
                if not self.running:
                    break
                if isinstance(queued_item, tuple) and len(queued_item) == 3:
                    phrase, provider, voice = queued_item
                elif isinstance(queued_item, tuple):
                    phrase, voice = queued_item
                    provider = self.config.get("provider", "edge")
                else:
                    phrase = queued_item
                    provider = self.config.get("provider", "edge")
                    voice = self.config.get("voice", "ru-RU-DmitryNeural")
                rate = self.config.get("rate", "+0%")
                volume = self.config.get("volume", "+0%")
                audio_dev = self.config.get("audio_device", "По умолчанию")
                await self._play_speech(phrase, voice, rate, volume, audio_dev, provider=provider)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.debug(f"TTS worker error: {e!r}")
                await asyncio.sleep(0.3)
            finally:
                self.queue.task_done()

    async def _play_speech(
        self,
        text: str,
        voice: str,
        rate: str,
        volume: str,
        device_name: str,
        proxy_url: str | None = None,
        provider: str = "edge",
    ):
        if not TTS_AVAILABLE or not text or not self.running:
            return

        tmp_path = None
        try:
            if not self.running:
                return

            from app.utils.http_client import get_proxy_settings, _normalize_proxy_setting
            # У TTS может быть собственный прокси (app_config.tts.proxy_url),
            # который приоритетнее общего app.proxy_url — см. пояснение у предупреждения
            # ниже про несовместимость edge-tts с SOCKS5.
            proxy_url = proxy_url or self.config.get("proxy_url") or get_proxy_settings("tts")
            proxy_url = _normalize_proxy_setting(proxy_url) if proxy_url is not None else None

            with tempfile.NamedTemporaryFile(delete=False, suffix=".mp3") as tmp_file:
                tmp_path = tmp_file.name

            if provider == "edge":
                if not EDGE_TTS_AVAILABLE:
                    raise RuntimeError("Движок Edge TTS недоступен: установите edge-tts.")
                for attempt in range(3):
                    communicate = edge_tts.Communicate(
                        text,
                        voice,
                        rate=rate,
                        volume=volume,
                        proxy=proxy_url
                    )
                    try:
                        await asyncio.wait_for(communicate.save(tmp_path), timeout=30)
                        break
                    except Exception as error:
                        if not _is_transient_tts_error(error) or attempt == 2:
                            raise
                        logger.debug(f"TTS: временная ошибка синтеза, повтор {attempt + 1}/2.")
                        await asyncio.sleep(attempt + 1)
            elif provider == "google":
                if not GOOGLE_TTS_AVAILABLE:
                    raise RuntimeError("Движок Google TTS недоступен: установите gTTS.")
                synthesis = gTTS(text=text, lang=voice)
                await asyncio.to_thread(synthesis.save, tmp_path)
            else:
                raise ValueError(f"Неизвестный движок TTS: {provider}")

            if not self.running:
                return

            device_id = None
            if device_name and device_name != "По умолчанию":
                devs = get_output_audio_devices()
                for d in devs:
                    if d["name"] == device_name:
                        device_id = d["id"]
                        break

            loop = asyncio.get_running_loop()
            await loop.run_in_executor(None, self._read_and_play_audio_sync, tmp_path, device_id)

        except asyncio.CancelledError:
            if AUDIO_AVAILABLE:
                try:
                    sd.stop()
                except Exception:
                    pass
            raise
        except Exception as e:
            if provider == "edge" and _is_transient_tts_error(e):
                # Раньше это предупреждение всегда советовало "указать прокси" — даже
                # когда общий прокси уже настроен и рабочий (используется чатами
                # Twitch/VK). Причина в том, что edge-tts синтезирует речь через
                # aiohttp, а aiohttp умеет ходить только через HTTP(S)-прокси: строка
                # вида socks5://... либо тихо игнорируется, либо валит соединение —
                # именно это и происходило здесь. Сообщение теперь называет
                # настоящую причину и не вводит в заблуждение, если прокси уже стоит.
                if proxy_url and proxy_url.split(":", 1)[0].lower().startswith("socks"):
                    logger.warning(
                        "🔊 TTS: Edge TTS не получил аудио. SOCKS-прокси не поддерживается; "
                        "задайте отдельный HTTP(S)-прокси в настройках озвучки."
                    )
                elif proxy_url:
                    scheme = proxy_url.split(":", 1)[0].lower()
                    logger.warning(
                        f"🔊 TTS: Не удалось получить аудио от Microsoft Edge TTS через прокси {scheme}. "
                        "Проверьте адрес прокси и доступность сервиса синтеза."
                    )
                else:
                    logger.warning(
                        "🔊 TTS: Microsoft Edge TTS не вернул аудио. Проверьте доступность сервиса "
                        "или укажите HTTP(S)-прокси в настройках озвучки."
                    )
            elif isinstance(e, RuntimeError) and "движок" in str(e).lower():
                logger.warning(f"🔊 TTS: {e}")
            else:
                # repr(e) у сетевых исключений edge-tts обычно содержит полный wss://
                # URL с TrustedClientToken/Sec-MS-GEC/ConnectionId — это токены доступа
                # к сервису синтеза речи, им не место в файле логов в открытом виде.
                logger.debug(f"TTS synthesis/playback error: {redact(repr(e))}")
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except Exception:
                    pass

    def _read_and_play_audio_sync(self, tmp_path: str, device_id):
        if not self.running:
            return
        try:
            data, samplerate = sf.read(tmp_path)
            sd.play(data, samplerate, device=device_id)
            sd.wait()
        except Exception as e:
            logger.debug(f"TTS audio playback error: {e!r}")
