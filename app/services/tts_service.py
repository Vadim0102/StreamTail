import asyncio
import re
import time
import tempfile
import os
from collections import OrderedDict
from app.utils.logger import logger

try:
    import edge_tts
    import sounddevice as sd
    import soundfile as sf
    TTS_AVAILABLE = True
except ImportError:
    TTS_AVAILABLE = False
    logger.warning("TTSService: edge-tts, sounddevice или soundfile не установлены.")


def get_output_audio_devices() -> list:
    """Возвращает список доступных устройств вывода звука."""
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
        if self.worker_task:
            self.worker_task.cancel()
            self.worker_task = None
        self.clear_queue()
        logger.info("🔊 TTS Сервис остановлен.")

    def clear_queue(self):
        while not self.queue.empty():
            try:
                self.queue.get_nowait()
                self.queue.task_done()
            except Exception:
                break

    def _schedule_history_summary(self):
        """Запускает таймер на 1 секунду для вывода одной сводной строчки в лог."""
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

        # 1. Глобальная проверка включения TTS
        if not self.config.get("enabled", False):
            return

        # 2. ИГНОРИРУЕМ ВСЮ ИСТОРИЮ И СТАРЫЕ СООБЩЕНИЯ (Группируем лог в одну строчку)
        msg_ts = data.get("timestamp", 0)
        is_old = bool(msg_ts and msg_ts < (self.start_time_ms - 3000))
        if data.get("is_history") or is_old:
            self._skipped_history_count += 1
            self._schedule_history_summary()
            return

        platform = str(data.get("platform", "")).lower()
        author_data = data.get("author", {})
        author_name = author_data.get("name", "Пользователь")
        text = str(data.get("text", "")).strip()

        # 3. Проверка фильтра платформ
        platforms_cfg = self.config.get("platforms", {})
        if not platforms_cfg.get(platform, True):
            return

        # 4. Проверка пропуска ботов
        if self.config.get("skip_bots", True):
            clean_author = author_name.lstrip("@")
            lower_author = clean_author.lower()
            if any(b in lower_author for b in ("bot", "streamelements", "nightbot", "moobot", "wizebot", "fossabot")):
                logger.debug(f"TTS: пропущен бот по имени @{clean_author}")
                return
            badges = author_data.get("badges", [])
            if "bot" in badges:
                return

        # 5. Проверка пропуска команд чата (начинающихся с ! и /)
        if self.config.get("skip_commands", True) and (text.startswith("!") or text.startswith("/")):
            logger.debug(f"TTS: пропущена чат-команда '{text}' от {author_name}")
            return

        # 6. Проверка черного списка пользователей
        blacklist_raw = self.config.get("blacklisted_users", "")
        if blacklist_raw:
            blacklisted = [u.strip().lower() for u in blacklist_raw.split(",") if u.strip()]
            if author_name.lower() in blacklisted:
                return

        # 7. Проверка регулярных выражений (Regex)
        regex_pat = self.config.get("regex_filter", "").strip()
        if regex_pat:
            try:
                if re.search(regex_pat, text, re.IGNORECASE):
                    return
            except Exception:
                pass

        # 8. Проверка повторов сообщений
        if self.config.get("skip_duplicates", True):
            cooldown = self.config.get("duplicate_cooldown", 15)
            now = time.time()
            clean_key = text.lower()
            if clean_key in self.seen_texts:
                last_time = self.seen_texts[clean_key]
                if now - last_time < cooldown:
                    logger.debug(f"TTS: пропущен повтор сообщения '{text}' от @{author_name}")
                    return
            self.seen_texts[clean_key] = now
            if len(self.seen_texts) > 200:
                self.seen_texts.popitem(last=False)

        # 9. Форматирование шаблона фраз
        if self.config.get("read_author", True):
            template = self.config.get("template", "{author} пишет: {text}")
            formatted_text = template.format(author=author_name, text=text)
        else:
            formatted_text = text

        # 10. Обрезка максимальной длины
        max_len = self.config.get("max_length", 150)
        if len(formatted_text) > max_len:
            formatted_text = formatted_text[:max_len] + "..."

        # 11. Проверка лимита очереди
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
                await asyncio.sleep(0.5)

    async def _play_speech(self, text: str, voice: str, rate: str, volume: str, device_name: str):
        if not TTS_AVAILABLE or not text:
            return

        tmp_path = None
        try:
            communicate = edge_tts.Communicate(text, voice, rate=rate, volume=volume)
            with tempfile.NamedTemporaryFile(delete=False, suffix=".mp3") as tmp_file:
                tmp_path = tmp_file.name

            await communicate.save(tmp_path)

            device_id = None
            if device_name and device_name != "По умолчанию":
                devs = get_output_audio_devices()
                for d in devs:
                    if d["name"] == device_name:
                        device_id = d["id"]
                        break

            loop = asyncio.get_running_loop()
            await loop.run_in_executor(None, self._read_and_play_audio_sync, tmp_path, device_id)

        except Exception as e:
            logger.debug(f"TTS synthesis/playback error: {e!r}")
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except Exception:
                    pass

    def _read_and_play_audio_sync(self, tmp_path: str, device_id):
        try:
            data, samplerate = sf.read(tmp_path)
            sd.play(data, samplerate, device=device_id)
            sd.wait()
        except Exception as e:
            logger.debug(f"TTS audio playback error: {e!r}")
