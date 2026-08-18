import asyncio
import re
import time
import tempfile
import os
from collections import OrderedDict
from app.utils.logger import logger
from app.utils.log_redact import redact

try:
    import edge_tts
    import sounddevice as sd
    import soundfile as sf
    TTS_AVAILABLE = True
except ImportError:
    TTS_AVAILABLE = False
    logger.warning("TTSService: edge-tts, sounddevice или soundfile не установлены.")


def get_output_audio_devices() -> list:
    devices = []
    if not TTS_AVAILABLE:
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


class TTSService:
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
        if TTS_AVAILABLE:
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

        if TTS_AVAILABLE:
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

        platforms_cfg = self.config.get("platforms", {})
        if not platforms_cfg.get(platform, True):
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

        if self.config.get("skip_commands", True) and (clean_text.startswith("!") or clean_text.startswith("/")):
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

        regex_pat = self.config.get("regex_filter", "").strip()
        if regex_pat:
            try:
                if re.search(regex_pat, clean_text, re.IGNORECASE):
                    return
            except Exception:
                pass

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

        if self.config.get("read_author", True):
            template = self.config.get("template", "{author} пишет: {text}")
            formatted_text = template.format(author=author_name, text=clean_text)
        else:
            formatted_text = clean_text

        max_len = self.config.get("max_length", 150)
        if len(formatted_text) > max_len:
            formatted_text = formatted_text[:max_len] + "..."

        max_queue = self.config.get("max_queue", 10)
        if self.queue.qsize() >= max_queue:
            logger.debug(f"TTS: Очередь переполнена ({self.queue.qsize()}/{max_queue}). Сообщение пропущено.")
            return

        await self.queue.put(formatted_text)

    async def speak_test(self, custom_settings: dict = None):
        cfg = custom_settings or self.config
        test_text = "Проверка озвучки чата StreamTail успешно выполнена."
        voice = cfg.get("voice", "ru-RU-DmitryNeural")
        rate = cfg.get("rate", "+0%")
        volume = cfg.get("volume", "+0%")
        audio_dev = cfg.get("audio_device", "По умолчанию")

        await self._play_speech(test_text, voice, rate, volume, audio_dev)

    async def _tts_worker(self):
        while self.running:
            try:
                phrase = await self.queue.get()
                if not self.running:
                    self.queue.task_done()
                    break

                voice = self.config.get("voice", "ru-RU-DmitryNeural")
                rate = self.config.get("rate", "+0%")
                volume = self.config.get("volume", "+0%")
                audio_dev = self.config.get("audio_device", "По умолчанию")

                await self._play_speech(phrase, voice, rate, volume, audio_dev)
                self.queue.task_done()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.debug(f"TTS worker error: {e!r}")
                await asyncio.sleep(0.3)

    async def _play_speech(self, text: str, voice: str, rate: str, volume: str, device_name: str):
        if not TTS_AVAILABLE or not text or not self.running:
            return

        tmp_path = None
        try:
            if not self.running:
                return

            from app.utils.http_client import get_proxy_settings
            # У TTS может быть собственный прокси (app_config.platforms.tts.proxy_url),
            # который приоритетнее общего app.proxy_url — см. пояснение у предупреждения
            # ниже про несовместимость edge-tts с SOCKS5.
            proxy_url = get_proxy_settings("tts")

            communicate = edge_tts.Communicate(
                text,
                voice,
                rate=rate,
                volume=volume,
                proxy=proxy_url
            )

            with tempfile.NamedTemporaryFile(delete=False, suffix=".mp3") as tmp_file:
                tmp_path = tmp_file.name

            await communicate.save(tmp_path)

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
            if TTS_AVAILABLE:
                try:
                    sd.stop()
                except Exception:
                    pass
            raise
        except Exception as e:
            err_msg = str(e)
            if "ClientConnectorError" in str(type(e)) or "ConnectionResetError" in err_msg or "Cannot connect" in err_msg:
                # Раньше это предупреждение всегда советовало "указать прокси" — даже
                # когда общий прокси уже настроен и рабочий (используется чатами
                # Twitch/VK). Причина в том, что edge-tts синтезирует речь через
                # aiohttp, а aiohttp умеет ходить только через HTTP(S)-прокси: строка
                # вида socks5://... либо тихо игнорируется, либо валит соединение —
                # именно это и происходило здесь. Сообщение теперь называет
                # настоящую причину и не вводит в заблуждение, если прокси уже стоит.
                if proxy_url:
                    scheme = proxy_url.split(":", 1)[0].lower()
                    if scheme.startswith("socks"):
                        logger.warning(
                            "🔊 TTS: Серверы синтеза Microsoft недоступны напрямую, а настроенный прокси "
                            f"({scheme}) не поддерживается движком озвучки — он умеет работать только "
                            "через HTTP/HTTPS-прокси. Укажите отдельный HTTP(S)-прокси для TTS "
                            "(app_config.platforms.tts.proxy_url) или общий прокси в формате http(s)://."
                        )
                    else:
                        logger.warning(
                            f"🔊 TTS: Не удалось подключиться к серверам синтеза Microsoft через прокси {scheme}. "
                            "Проверьте его доступность в Настройках StreamTail."
                        )
                else:
                    logger.warning(
                        "🔊 TTS: Серверы синтеза Microsoft заблокированы провайдером или сбросили соединение. "
                        "Укажите SOCKS5/HTTP прокси в Настройках StreamTail!"
                    )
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
