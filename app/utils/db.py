import copy
import json
import sqlite3
import threading
from contextlib import contextmanager
from typing import Any, Generator

from app.utils import crypto
from app.utils.logger import logger
from app.utils.paths import get_app_data_dir


class DatabaseManager:
    """Потокобезопасная СУБД на базе SQLite с шифрованием чувствительных полей."""

    def __init__(self) -> None:
        self.db_path = get_app_data_dir() / "streamtail.db"
        self._lock = threading.Lock()
        self._settings_cache: dict[str, Any] = {}
        self._tokens_cache: dict[str, Any] = {}
        self._initialized = False

    @contextmanager
    def get_connection(self) -> Generator[sqlite3.Connection, None, None]:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        try:
            yield conn
        finally:
            conn.close()

    def init_db(self) -> None:
        if self._initialized:
            return

        with self._lock:
            if self._initialized:
                return

            with self.get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS settings (
                        key TEXT PRIMARY KEY,
                        value TEXT
                    )
                """)
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS tokens (
                        platform TEXT PRIMARY KEY,
                        token_data TEXT
                    )
                """)
                conn.commit()

                self._load_cache(cursor)

            self._initialized = True

    def _load_cache(self, cursor: sqlite3.Cursor) -> None:
        cursor.execute("SELECT key, value FROM settings")
        for row in cursor.fetchall():
            decrypted = crypto.decrypt_text(row["value"])
            if decrypted:
                try:
                    self._settings_cache[row["key"]] = json.loads(decrypted)
                except Exception:
                    self._settings_cache[row["key"]] = decrypted
            else:
                # Если расшифровка не удалась, НЕ пытаемся парсить зашифрованный мусор
                logger.warning(f"DB: Не удалось расшифровать ключ '{row['key']}'. Сброс значения.")
                self._settings_cache[row["key"]] = None

        cursor.execute("SELECT platform, token_data FROM tokens")
        corrupted_tokens = []
        for row in cursor.fetchall():
            decrypted = crypto.decrypt_text(row["token_data"])
            if decrypted:
                try:
                    self._tokens_cache[row["platform"]] = json.loads(decrypted)
                except Exception as e:
                    logger.warning(f"DB: Ошибка декодирования токена {row['platform']}: {e!r}")
                    corrupted_tokens.append(row["platform"])
            else:
                logger.warning(f"DB: Ошибка расшифровки токена для {row['platform']}.")
                corrupted_tokens.append(row["platform"])

        # Удаляем поврежденные токены из БД, чтобы не мешать приложению работать
        if corrupted_tokens:
            for plat in corrupted_tokens:
                cursor.execute("DELETE FROM tokens WHERE platform = ?", (plat,))
            cursor.connection.commit()

    def get_setting(self, key: str, default: Any = None) -> Any:
        self.init_db()
        # deepcopy: иначе вызывающий код мутирует кэш по ссылке (и set_token/set_setting считают, что менять нечего)
        return copy.deepcopy(self._settings_cache.get(key, default))

    def set_setting(self, key: str, value: Any) -> None:
        self.init_db()
        self._settings_cache[key] = copy.deepcopy(value)
        val_str = json.dumps(value, ensure_ascii=False)
        encrypted = crypto.encrypt_text(val_str)

        with self._lock:
            with self.get_connection() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                    (key, encrypted),
                )
                conn.commit()

    def get_token(self, platform: str) -> dict[str, Any] | None:
        self.init_db()
        return copy.deepcopy(self._tokens_cache.get(platform))

    def set_token(self, platform: str, data: dict[str, Any]) -> None:
        self.init_db()
        self._tokens_cache[platform] = copy.deepcopy(data)
        val_str = json.dumps(data, ensure_ascii=False)
        encrypted = crypto.encrypt_text(val_str)

        with self._lock:
            with self.get_connection() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO tokens (platform, token_data) VALUES (?, ?)",
                    (platform, encrypted),
                )
                conn.commit()

    def clear_token(self, platform: str) -> None:
        self.init_db()
        self._tokens_cache.pop(platform, None)
        with self._lock:
            with self.get_connection() as conn:
                conn.execute("DELETE FROM tokens WHERE platform = ?", (platform,))
                conn.commit()


# Глобальный синглтон СУБД
db_manager = DatabaseManager()

def get_setting(key: str, default: Any = None) -> Any:
    return db_manager.get_setting(key, default)

def set_setting(key: str, value: Any) -> None:
    db_manager.set_setting(key, value)

def get_token(platform: str) -> dict[str, Any] | None:
    return db_manager.get_token(platform)

def set_token(platform: str, data: dict[str, Any]) -> None:
    db_manager.set_token(platform, data)

def clear_token(platform: str) -> None:
    db_manager.clear_token(platform)
