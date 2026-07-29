import sqlite3
import json
import threading
from app.utils import crypto
from app.utils.paths import get_app_data_dir
from app.utils.logger import logger

DB_PATH = get_app_data_dir() / "streamtail.db"
_settings_cache = {}
_tokens_cache = {}
_db_initialized = False
_db_lock = threading.Lock()


def _get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db():
    global _db_initialized
    if _db_initialized:
        return
    with _db_lock:
        if _db_initialized:
            return
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)

        with _get_connection() as conn:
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

            cursor.execute("SELECT key, value FROM settings")
            for key, raw_val in cursor.fetchall():
                decrypted = crypto.decrypt_text(raw_val)
                if decrypted:
                    try:
                        _settings_cache[key] = json.loads(decrypted)
                    except Exception:
                        _settings_cache[key] = decrypted
                else:
                    try:
                        _settings_cache[key] = json.loads(raw_val)
                    except Exception:
                        logger.warning(f"DB: Не удалось расшифровать ключ '{key}'. Настройка будет пересоздана.")

            cursor.execute("SELECT platform, token_data FROM tokens")
            corrupted_tokens = []
            for platform, raw_val in cursor.fetchall():
                decrypted = crypto.decrypt_text(raw_val)
                if decrypted:
                    try:
                        _tokens_cache[platform] = json.loads(decrypted)
                    except Exception:
                        corrupted_tokens.append(platform)
                else:
                    try:
                        _tokens_cache[platform] = json.loads(raw_val)
                    except Exception:
                        corrupted_tokens.append(platform)

            if corrupted_tokens:
                for plat in corrupted_tokens:
                    cursor.execute("DELETE FROM tokens WHERE platform = ?", (plat,))
                conn.commit()

        _db_initialized = True


def get_setting(key: str, default=None):
    init_db()
    val = _settings_cache.get(key)
    return default if val is None else val


def set_setting(key: str, value):
    init_db()
    _settings_cache[key] = value
    with _db_lock:
        with _get_connection() as conn:
            val_str = json.dumps(value, ensure_ascii=False)
            encrypted_val = crypto.encrypt_text(val_str)
            conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, encrypted_val))
            conn.commit()


def get_token(platform: str) -> dict | None:
    init_db()
    return _tokens_cache.get(platform)


def set_token(platform: str, data: dict):
    init_db()
    _tokens_cache[platform] = data
    with _db_lock:
        with _get_connection() as conn:
            val_str = json.dumps(data, ensure_ascii=False)
            encrypted_val = crypto.encrypt_text(val_str)
            conn.execute("INSERT OR REPLACE INTO tokens (platform, token_data) VALUES (?, ?)", (platform, encrypted_val))
            conn.commit()


def clear_token(platform: str):
    init_db()
    _tokens_cache.pop(platform, None)
    with _db_lock:
        with _get_connection() as conn:
            conn.execute("DELETE FROM tokens WHERE platform = ?", (platform,))
            conn.commit()
