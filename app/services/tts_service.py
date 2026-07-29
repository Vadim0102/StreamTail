import asyncio
import os
import re
import tempfile
import time
from app.utils.logger import logger

try:
    import edge_tts
    EDGE_TTS_AVAILABLE = True
except ImportError:
    EDGE_TTS_AVAILABLE = False
    logger.warning("edge-tts не установлен. Озвучка чата недоступна.")

try:
    import sounddevice as sd
    import soundfile as sf
    SOUNDDEVICE_AVAILABLE = True
except Exception:
    SOUNDDEVICE_AVAILABLE = False

try:
    import pygame
    pygame.mixer.init()
    PYGAME_AVAILABLE = True
except Exception:
    PYGAME_AVAILABLE = False


# Список распространенных чат-ботов
KNOWN_BOTS = {
    "streamelements", "nightbot", "moobot", "wizebot",
    "fossabot", "streamlabs", "ankhbot", "restream",
    "botrix", "chatty", "deepbot", "lioranboard"
}

# Регулярное выражение эмодзи
EMOJI_REGEX = re.compile(
    "["
    "\U0001F300-\U0001F5FF"  # Символы и пиктограммы
    "\U0001F600-\U0001F64F"  # Эмодзи лиц (Emoticons)
    "\U0001F680-\U0001F6FF"  # Транспорт и карты
    "\U0001F900-\U0001F9FF"  # Дополнительные значки
    "\U0001FA70-\U0001FAF6"  # Расширенные значки Ext-A
    "\u2600-\u26FF"          # Разные символы
    "\u2700-\u27BF"          # Динбаты
    "\uFE0E\uFE0F\u200D"      # Селекторы вариантов и ZWJ
    "]+",
    flags=re.UNICODE
)


def get_output_audio_devices() -> list[dict]:
    """Возвращает список доступных устройств вывода звука."""
    devices_list = []
    if SOUNDDEVICE_AVAILABLE:
        try:
            raw_devs = sd.query_devices()
            for idx, dev in enumerate(raw_devs):
                if dev.get("max_output_channels", 0) > 0:
                    dev_name = dev.get("name", f"Device {idx}")
                    devices_list.append({"id": idx, "name": f"{dev_name} (ID: {idx})", "raw_name": dev_name})
        except Exception as e:
            logger.debug(f"TTS: ошибка запроса устройств вывода: {e!r}")
    return devices_list


def clean_text_for_tts(text: str, max_length: int = 150) -> str:
    """Очищает текст от веб-ссылок, сохраняя смайлики, скобки и знаки."""
    if not text:
        return ""

    # 1. Удаляем полные ссылки HTTP/HTTPS и www
    text = re.sub(r'https?://[^\s<>"]+|www\.[^\s<>"]+', '', text, flags=re.IGNORECASE)

    # 2. Удаляем короткие доменные ссылки
    text = re.sub(r'\b(?:[a-zA-Z0-9-]+\.)+(?:com|ru|net|org|io|me|tv|gg|live|co|app)(?:/[^\s<>"]*)?\b', '', text, flags=re.IGNORECASE)

    # 3. Схлопываем лишние пробелы и обрезаем
    text = re.sub(r'\s+', ' ', text).strip()

    if not text:
        return ""

    # 4. Ограничиваем максимальную длину сообщения
    if len(text) > max_length:
        text = text[:max_length].rsplit(' ', 1)[0] + "..."

    return text


class TTSService:
    def __init__(self, config: dict, event_bus):
        self.config = config
        self.event_bus = event_bus
        self.queue = asyncio.Queue()
        self._worker_task = None
        self._running = False
        self._recent_texts = {}  # Кэш дубликатов фраз {text: timestamp}

        self.event_bus.subscribe("chat.message_received", self.on_message_received)

    def start(self):
        if self._running:
            return
        self._running = True
        self._worker_task = asyncio.create_task(self._tts_worker())
        logger.info("🔊 TTS Сервис озвучки чата запущен.")

    def stop(self):
        self._running = False
        if self._worker_task:
            self._worker_task.cancel()
            self._worker_task = None
        logger.info("🔊 TTS Сервис остановлен.")

    def clear_queue(self):
        """Мгновенно очищает очередь сообщений и останавливает текущую речь."""
        while not self.queue.empty():
            try:
                self.queue.get_nowait()
                self.queue.task_done()
            except Exception:
                break

        if SOUNDDEVICE_AVAILABLE:
            try:
                sd.stop()
            except Exception:
                pass

        if PYGAME_AVAILABLE:
            try:
                pygame.mixer.music.stop()
                pygame.mixer.music.unload()
            except Exception:
                pass

        logger.info("🔊 TTS: Очередь озвучки очищена по запросу пользователя.")

    async def on_message_received(self, data: dict):
        tts_cfg = self.config.get("tts", {})
        if not tts_cfg.get("enabled", False):
            return

        if data.get("is_history"):
            return

        platform = data.get("platform", "").lower()
        enabled_platforms = tts_cfg.get("platforms", {})
        if enabled_platforms and not enabled_platforms.get(platform, True):
            return

        if platform == "sys" or data.get("id", "").startswith("echo_"):
            return

        author_info = data.get("author", {})
        author = author_info.get("name", "User")
        author_lower = author.lower().strip()
        raw_text = data.get("text", "").strip()

        # 1. Проверка на чат-команды (!ping, !uptime, /me)
        if tts_cfg.get("skip_commands", True):
            if raw_text.startswith("!") or raw_text.startswith("/"):
                logger.debug(f"TTS: пропущена чат-команда '{raw_text}' от {author}")
                return

        # 2. Фильтрация и пропуск ботов
        if tts_cfg.get("skip_bots", True):
            if author_lower.endswith("bot"):
                logger.debug(f"TTS: пропущен бот по имени {author}")
                return
            if author_lower in KNOWN_BOTS:
                logger.debug(f"TTS: пропущен известный бот {author}")
                return
            badges = author_info.get("badges", [])
            if "bot" in badges or author_info.get("is_bot"):
                logger.debug(f"TTS: пропущен пользователь с бейджем бота {author}")
                return

        # 3. Черный список пользователей (через запятую)
        blacklisted_raw = tts_cfg.get("blacklisted_users", "")
        if blacklisted_raw:
            blacklist = [u.strip().lower() for u in re.split(r'[,;\n]+', blacklisted_raw) if u.strip()]
            if author_lower in blacklist:
                logger.debug(f"TTS: пропущен пользователь из черного списка {author}")
                return

        # 4. Регулярные выражения (Regex)
        regex_pattern = tts_cfg.get("regex_filter", "").strip()
        if regex_pattern:
            try:
                if re.search(regex_pattern, raw_text, re.IGNORECASE):
                    logger.debug(f"TTS: пропущена фраза по Regex: '{raw_text}'")
                    return
            except Exception as ex:
                logger.debug(f"TTS: ошибка синтаксиса Regex ({regex_pattern}): {ex!r}")

        # 5. Очистка текста
        max_len = tts_cfg.get("max_length", 150)
        cleaned_text = clean_text_for_tts(raw_text, max_length=max_len)
        if not cleaned_text:
            return

        # 6. ЗАЩИТА ОТ ДУБЛИКАТОВ И ФЛУДА ОДИНАКОВЫМ ТЕКСТОМ ("WW", "лол", "плюс")
        if tts_cfg.get("skip_duplicates", True):
            cooldown = tts_cfg.get("duplicate_cooldown", 15)
            now = time.time()
            norm_text = cleaned_text.lower().strip()

            # Удаляем устаревшие записи из кэша повторов
            self._recent_texts = {t: ts for t, ts in self._recent_texts.items() if now - ts < cooldown}

            if norm_text in self._recent_texts:
                logger.debug(f"TTS: пропущен повтор сообщения '{cleaned_text}' от {author}")
                return

            self._recent_texts[norm_text] = now

        # 7. Защита от переполнения очереди при массовых рейдах
        max_q = tts_cfg.get("max_queue", 10)
        if self.queue.qsize() >= max_q:
            logger.debug(f"TTS: Очередь переполнена ({self.queue.qsize()}/{max_q}). Сообщение пропущено.")
            return

        template = tts_cfg.get("template", "{author} пишет: {text}")
        if not tts_cfg.get("read_author", True):
            template = "{text}"

        try:
            formatted_text = template.format(author=author, text=cleaned_text)
        except Exception:
            formatted_text = f"{author}: {cleaned_text}"

        await self.queue.put(formatted_text)

    async def speak_test(self, custom_settings: dict = None):
        """Воспроизводит тестовую фразу."""
        tts_cfg = custom_settings or self.config.get("tts", {})
        author = "Иван"
        raw_text = "Привет всем зрителям трансляции! :)"

        max_len = tts_cfg.get("max_length", 150)
        cleaned_text = clean_text_for_tts(raw_text, max_length=max_len)
        if not cleaned_text:
            return

        template = tts_cfg.get("template", "{author} пишет: {text}")
        if not tts_cfg.get("read_author", True):
            template = "{text}"

        try:
            formatted_text = template.format(author=author, text=cleaned_text)
        except Exception:
            formatted_text = f"{author}: {cleaned_text}"

        await self._speak_text(formatted_text, custom_cfg=tts_cfg)

    async def _speak_text(self, text: str, custom_cfg: dict = None):
        if not EDGE_TTS_AVAILABLE:
            logger.warning("TTS: Библиотека edge-tts не установлена.")
            return

        tts_cfg = custom_cfg or self.config.get("tts", {})
        voice = tts_cfg.get("voice", "ru-RU-DmitryNeural")
        rate = tts_cfg.get("rate", "+0%")
        volume = tts_cfg.get("volume", "+0%")
        target_device = tts_cfg.get("audio_device", "")

        if " " in voice:
            voice = voice.split(" ")[0]

        temp_file = os.path.join(tempfile.gettempdir(), f"tts_{int(time.time() * 1000)}_{os.urandom(4).hex()}.mp3")

        try:
            communicate = edge_tts.Communicate(text, voice, rate=rate, volume=volume)
            await communicate.save(temp_file)

            if os.path.exists(temp_file) and os.path.getsize(temp_file) > 100:
                if SOUNDDEVICE_AVAILABLE:
                    try:
                        data, samplerate = sf.read(temp_file)

                        device_param = None
                        if target_device and str(target_device).strip() and str(target_device) != "По умолчанию":
                            raw_dev = str(target_device).strip()
                            if "(ID: " in raw_dev:
                                try:
                                    device_param = int(raw_dev.split("(ID: ")[1].rstrip(")"))
                                except Exception:
                                    device_param = raw_dev
                            elif raw_dev.isdigit():
                                device_param = int(raw_dev)
                            else:
                                device_param = raw_dev

                        sd.play(data, samplerate, device=device_param)
                        while sd.get_stream().active and self._running:
                            await asyncio.sleep(0.05)
                        sd.stop()
                    except Exception as play_ex:
                        logger.debug(f"TTS: ошибка воспроизведения звука: {play_ex!r}")

                elif PYGAME_AVAILABLE:
                    try:
                        pygame.mixer.music.load(temp_file)
                        pygame.mixer.music.play()

                        while pygame.mixer.music.get_busy() and self._running:
                            await asyncio.sleep(0.05)

                        pygame.mixer.music.unload()
                    except Exception as pyg_ex:
                        logger.debug(f"TTS: ошибка pygame воспроизведения: {pyg_ex!r}")

        except Exception as e:
            logger.debug(f"TTS: фраза '{text}' пропущена диктором: {e!r}")
        finally:
            if os.path.exists(temp_file):
                try:
                    os.remove(temp_file)
                except Exception:
                    pass

    async def _tts_worker(self):
        while self._running:
            try:
                text = await self.queue.get()
                await self._speak_text(text)
                self.queue.task_done()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"TTS Service worker error: {e!r}")
                await asyncio.sleep(1)
