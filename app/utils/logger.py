import sys
import logging
from loguru import logger
from app.utils.paths import get_app_data_dir

# Список шумящих сторонних библиотек
NOISY_LOGGERS = [
    "asyncio",
    "httpcore",
    "httpx",
    "websockets",
    "urllib3",
    "PIL",
    "uvicorn",
    "uvicorn.access",
    "uvicorn.error",
    "hpack",
    "charset_normalizer",
    "pytchat",
    "aiohttp",
    "edge_tts",
]

# Очищаем дефолтные обработчики Loguru
logger.remove()


# Перенаправление и фильтрация стандартных логов Python в Loguru
class InterceptHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        # Игнорируем технический трассировочный спам сторонних библиотек ниже уровня WARNING
        if any(record.name.startswith(noisy) for noisy in NOISY_LOGGERS):
            if record.levelno < logging.WARNING:
                return
        if record.exc_info and type(record.exc_info[1]).__name__ in {
            "ClientConnectorError", "ServerTimeoutError", "ClientOSError",
            "ServerDisconnectedError",
        }:
            # Сетевые сбои Edge TTS обрабатываются сервисом и логируются коротким
            # сообщением; traceback aiohttp/asyncio только засоряет лог.
            if any(record.name.startswith(noisy) for noisy in ("aiohttp", "edge_tts", "asyncio")):
                return

        try:
            level = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno

        frame, depth = sys._getframe(6), 6
        while frame and frame.f_code.co_filename == logging.__file__:
            frame = frame.f_back
            depth += 1

        logger.opt(depth=depth, exception=record.exc_info).log(level, record.getMessage())


# Настраиваем перехват логирования
logging.basicConfig(handlers=[InterceptHandler()], level=logging.INFO, force=True)

# Глушим технические логи системных библиотек
for noisy_logger_name in NOISY_LOGGERS:
    logging.getLogger(noisy_logger_name).setLevel(logging.WARNING)

# Вывод в консоль
if sys.stdout is not None and hasattr(sys.stdout, "write"):
    try:
        logger.add(
            sys.stdout,
            format="<green>{time:YYYY-MM-DD HH:mm:ss}</green> | <level>{level: <8}</level> | <cyan>{name}</cyan>:<cyan>{function}</cyan> - <level>{message}</level>",
            backtrace=True,
            # diagnose=True дампит значения локальных переменных (токены, Authorization) в лог
            diagnose=False
        )
    except Exception:
        pass

# Архивирование старых логов при запуске и per-run файл логов
try:
    logs_dir = get_app_data_dir() / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    # Archive existing files (except archive dir) into a single zip with timestamp
    try:
        archive_dir = logs_dir / "archive"
        archive_dir.mkdir(parents=True, exist_ok=True)
        # collect files in logs_dir and nested raw/ directory for archival
        import time as _time
        _now = _time.time()
        # Не трогаем файлы, в которые писали совсем недавно: они могут принадлежать
        # уже запущенному экземпляру приложения (второй запуск / CLI).
        _ACTIVE_WINDOW_SEC = 120

        def _is_recent(path) -> bool:
            try:
                return (_now - path.stat().st_mtime) < _ACTIVE_WINDOW_SEC
            except OSError:
                return True

        # Чистим старые архивы (retention Loguru на них не распространяется)
        _ARCHIVE_RETENTION_SEC = 10 * 24 * 3600
        for old_zip in archive_dir.glob("logs_archive_*.zip"):
            try:
                if (_now - old_zip.stat().st_mtime) > _ARCHIVE_RETENTION_SEC:
                    old_zip.unlink()
            except Exception:
                pass

        existing = []
        for p in logs_dir.iterdir():
            if p.is_file() and not _is_recent(p):
                existing.append(p)
            elif p.is_dir() and p.name == 'raw':
                for sub in p.rglob('*'):
                    if sub.is_file() and not _is_recent(sub):
                        existing.append(sub)
        if existing:
            import zipfile, datetime
            ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            archive_path = archive_dir / f"logs_archive_{ts}.zip"
            with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for p in existing:
                    try:
                        # store with relative path inside archive for clarity
                        rel = p.relative_to(logs_dir)
                        zf.write(p, arcname=str(rel))
                    except Exception:
                        pass
            # remove originals after archival
            for p in existing:
                try:
                    p.unlink()
                except Exception:
                    pass
    except Exception as e:
        logger.debug(f"logger: failed to archive old logs: {e!r}")

    # Per-run main app log file
    import time
    run_id = time.strftime("%Y%m%d_%H%M%S")
    log_file = logs_dir / f"streamtail_{run_id}.log"
    logger.add(
        str(log_file),
        rotation="5 MB",
        retention="10 days",
        level="DEBUG",
        encoding="utf-8",
        backtrace=True,
        diagnose=False
    )
except Exception as e:
    if sys.stderr is not None and hasattr(sys.stderr, "write"):
        sys.stderr.write(f"Failed to initialize file logger: {e}\n")

__all__ = ["logger"]
