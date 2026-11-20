import copy
import json
import sqlite3
import threading
import uuid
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
        conn.execute("PRAGMA foreign_keys=ON;")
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
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS users (
                        id TEXT PRIMARY KEY,
                        display_name TEXT NOT NULL,
                        role TEXT NOT NULL DEFAULT 'viewer',
                        color TEXT NOT NULL DEFAULT '#89b4fa',
                        created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
                        updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
                        sync_version INTEGER NOT NULL DEFAULT 1
                    )
                """)
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS user_identities (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                        platform TEXT NOT NULL,
                        platform_user_id TEXT NOT NULL,
                        platform_username TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
                        UNIQUE(platform, platform_user_id)
                    )
                """)
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS donations (
                        id TEXT PRIMARY KEY,
                        provider TEXT NOT NULL,
                        external_id TEXT NOT NULL,
                        username TEXT NOT NULL DEFAULT '',
                        amount TEXT NOT NULL DEFAULT '',
                        currency TEXT NOT NULL DEFAULT '',
                        amount_main TEXT NOT NULL DEFAULT '',
                        message TEXT NOT NULL DEFAULT '',
                        received_at INTEGER NOT NULL,
                        UNIQUE(provider, external_id)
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

    def list_users(self, limit: int = 200) -> list[dict[str, Any]]:
        self.init_db()
        with self._lock, self.get_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM users ORDER BY display_name COLLATE NOCASE LIMIT ?",
                (max(1, min(limit, 500)),),
            ).fetchall()
            users = [dict(row, identities=[]) for row in rows]
            if not users:
                return users
            by_id = {user["id"]: user for user in users}
            placeholders = ",".join("?" for _ in by_id)
            identities = conn.execute(
                f"SELECT id, user_id, platform, platform_user_id, platform_username, created_at "
                f"FROM user_identities WHERE user_id IN ({placeholders}) ORDER BY platform, platform_username",
                tuple(by_id),
            ).fetchall()
            for identity in identities:
                by_id[identity["user_id"]]["identities"].append(dict(identity))
            return users

    def get_user(self, user_id: str) -> dict[str, Any] | None:
        self.init_db()
        with self._lock, self.get_connection() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            if not row:
                return None
            user = dict(row)
            user["identities"] = [
                dict(identity) for identity in conn.execute(
                    "SELECT id, platform, platform_user_id, platform_username, created_at "
                    "FROM user_identities WHERE user_id = ? ORDER BY platform, platform_username",
                    (user_id,),
                ).fetchall()
            ]
            return user

    def find_user_by_identity(self, platform: str, platform_user_id: str) -> dict[str, Any] | None:
        self.init_db()
        with self._lock, self.get_connection() as conn:
            row = conn.execute(
                "SELECT u.* FROM users u JOIN user_identities i ON i.user_id = u.id "
                "WHERE i.platform = ? AND i.platform_user_id = ?",
                (platform.lower(), platform_user_id),
            ).fetchone()
            return dict(row) if row else None

    def create_user(self, display_name: str, role: str, color: str) -> dict[str, Any]:
        self.init_db()
        user_id = str(uuid.uuid4())
        with self._lock, self.get_connection() as conn:
            conn.execute(
                "INSERT INTO users (id, display_name, role, color) VALUES (?, ?, ?, ?)",
                (user_id, display_name, role, color),
            )
            conn.commit()
        result = self.get_user(user_id)
        if result is None:
            raise RuntimeError("Не удалось прочитать созданную запись пользователя.")
        return result

    def update_user(self, user_id: str, fields: dict[str, str]) -> dict[str, Any] | None:
        allowed = {"display_name", "role", "color"}
        updates = {key: value for key, value in fields.items() if key in allowed}
        if not updates:
            return self.get_user(user_id)
        self.init_db()
        assignments = ", ".join(f"{key} = ?" for key in updates)
        values = [*updates.values(), user_id]
        with self._lock, self.get_connection() as conn:
            cursor = conn.execute(
                f"UPDATE users SET {assignments}, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), "
                "sync_version = sync_version + 1 WHERE id = ?",
                values,
            )
            conn.commit()
            if not cursor.rowcount:
                return None
        return self.get_user(user_id)

    def delete_user(self, user_id: str) -> bool:
        self.init_db()
        with self._lock, self.get_connection() as conn:
            cursor = conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
            conn.commit()
            return cursor.rowcount > 0

    def add_user_identity(
        self, user_id: str, platform: str, platform_user_id: str, platform_username: str
    ) -> dict[str, Any] | None:
        self.init_db()
        with self._lock, self.get_connection() as conn:
            if not conn.execute("SELECT 1 FROM users WHERE id = ?", (user_id,)).fetchone():
                return None
            conn.execute(
                "INSERT INTO user_identities (user_id, platform, platform_user_id, platform_username) "
                "VALUES (?, ?, ?, ?)",
                (user_id, platform.lower(), platform_user_id, platform_username),
            )
            conn.execute(
                "UPDATE users SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), "
                "sync_version = sync_version + 1 WHERE id = ?",
                (user_id,),
            )
            conn.commit()
        return self.get_user(user_id)

    def remove_user_identity(self, user_id: str, identity_id: int) -> bool:
        self.init_db()
        with self._lock, self.get_connection() as conn:
            cursor = conn.execute(
                "DELETE FROM user_identities WHERE id = ? AND user_id = ?",
                (identity_id, user_id),
            )
            if cursor.rowcount:
                conn.execute(
                    "UPDATE users SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), "
                    "sync_version = sync_version + 1 WHERE id = ?",
                    (user_id,),
                )
            conn.commit()
            return cursor.rowcount > 0

    def save_donation(
        self,
        external_id: str,
        username: str,
        amount: str,
        currency: str,
        amount_main: str,
        message: str,
        received_at: int,
    ) -> bool:
        self.init_db()
        donation_id = str(uuid.uuid4())
        with self._lock, self.get_connection() as conn:
            cursor = conn.execute(
                "INSERT OR IGNORE INTO donations "
                "(id, provider, external_id, username, amount, currency, amount_main, message, received_at) "
                "VALUES (?, 'donationalerts', ?, ?, ?, ?, ?, ?, ?)",
                (donation_id, external_id, username, amount, currency, amount_main, message, received_at),
            )
            conn.commit()
            return cursor.rowcount > 0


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
