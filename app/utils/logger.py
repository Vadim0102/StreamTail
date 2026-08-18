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
            diagnose=True
        )
    except Exception:
        pass

# Настройка записи логов в файл внутри директории AppData
try:
    log_file = get_app_data_dir() / "logs" / "streamtail.log"
    log_file.parent.mkdir(parents=True, exist_ok=True)
    logger.add(
        str(log_file),
        rotation="5 MB",
        retention="10 days",
        level="DEBUG",
        encoding="utf-8",
        backtrace=True,
        diagnose=True
    )
except Exception as e:
    if sys.stderr is not None and hasattr(sys.stderr, "write"):
        sys.stderr.write(f"Failed to initialize file logger: {e}\n")

__all__ = ["logger"]
