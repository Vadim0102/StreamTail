import asyncio
import math
import re
import sqlite3
from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from fastapi import Request
from pydantic import BaseModel
import secrets
from app.utils import db
from app.utils.logger import logger
from app.utils import profile_manager
from app.auth.token_store import get_token, is_token_valid
from app.utils.config import save_config
from app.utils.platform_preview import get_platform_preview_url


def _verify_api_token(
    request: Request,
    token: str | None = Query(None),
    authorization: str | None = Header(None),
    x_api_token: str | None = Header(None),
):
    """Проверяет доступ к API: admin-токен имеет полный доступ, overlay-токен — только чтение."""
    config = db.get_setting("app_config") or {}
    app_config = config.get("app", {}) or {}
    admin_token = str(app_config.get("admin_token", "")).strip()
    overlay_token = str(app_config.get("overlay_token", "")).strip()
    if not admin_token and not overlay_token:
        return

    provided = None
    if token:
        provided = token
    elif x_api_token:
        provided = x_api_token
    elif authorization and authorization.lower().startswith("bearer "):
        provided = authorization[7:].strip()

    # compare_digest — сравнение за константное время (защита от timing-атак)
    if not provided:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Недействительный или отсутствующий API токен StreamTail."
        )
    admin_ok = bool(admin_token) and secrets.compare_digest(provided.encode("utf-8"), admin_token.encode("utf-8"))
    overlay_ok = bool(overlay_token) and secrets.compare_digest(provided.encode("utf-8"), overlay_token.encode("utf-8"))
    if admin_ok:
        return
    if overlay_ok and request.method.upper() in {"GET", "HEAD", "OPTIONS"}:
        return
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Недостаточно прав для выполнения этой операции.",
    )


# Публичным остаётся ТОЛЬКО read-only статус «включена ли защита» (нужен панели,
# чтобы понять, спрашивать ли ключ). Всё, что меняет защиту, требует авторизации.
public_router = APIRouter()


def _stored_config() -> dict:
    return db.get_setting("app_config") or {}


@public_router.get("/api/access")
async def access_status():
    config = _stored_config()
    app_config = config.get("app", {}) or {}
    overlay_token = str(app_config.get("overlay_token") or "").strip()
    admin_token = str(app_config.get("admin_token") or "").strip()
    return {"enabled": bool(overlay_token or admin_token)}


# Подключаем зависимость авторизации ко всем остальным эндпоинтам
router = APIRouter(dependencies=[Depends(_verify_api_token)])


def _verify_admin_api_token(
    token: str | None = Query(None),
    authorization: str | None = Header(None),
    x_api_token: str | None = Header(None),
):
    config = _stored_config()
    app_config = config.get("app", {}) or {}
    admin_token = str(app_config.get("admin_token") or "").strip()
    overlay_token = str(app_config.get("overlay_token") or "").strip()
    if not admin_token and not overlay_token:
        return

    provided = token or x_api_token
    if not provided and authorization and authorization.lower().startswith("bearer "):
        provided = authorization[7:].strip()
    if not provided or not admin_token or not secrets.compare_digest(
        provided.encode("utf-8"), admin_token.encode("utf-8")
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Для управления ключами нужен администраторский токен.",
        )


def _set_overlay_token(token: str) -> None:
    """Меняет overlay_token и в БД, и в конфиге ядра в памяти (иначе следующее сохранение настроек его затрёт)."""
    from app.ui.web.server import get_core_app
    core_app = get_core_app()
    if core_app:
        core_app.config.setdefault("app", {})["overlay_token"] = token
        profile_manager.save_current_profile_config(core_app.config)
    else:
        config = _stored_config()
        config.setdefault("app", {})["overlay_token"] = token
        save_config(config)


def _set_access_tokens(overlay_token: str, admin_token: str) -> None:
    from app.ui.web.server import get_core_app
    core_app = get_core_app()
    if core_app:
        app_config = core_app.config.setdefault("app", {})
        app_config["overlay_token"] = overlay_token
        app_config["admin_token"] = admin_token
        profile_manager.save_current_profile_config(core_app.config)
    else:
        config = _stored_config()
        app_config = config.setdefault("app", {})
        app_config["overlay_token"] = overlay_token
        app_config["admin_token"] = admin_token
        save_config(config)


# Если защита выключена, _verify_api_token пропускает первичное включение;
# при включённой защите эти действия требуют администраторский ключ.
@router.post("/api/access/enable")
async def enable_access():
    app_config = _stored_config().get("app", {}) or {}
    overlay_token = str(app_config.get("overlay_token") or "").strip()
    admin_token = str(app_config.get("admin_token") or "").strip()
    if not overlay_token:
        overlay_token = secrets.token_urlsafe(32)
    if not admin_token:
        admin_token = secrets.token_urlsafe(32)
    _set_access_tokens(overlay_token, admin_token)
    return {"enabled": True, "token": overlay_token, "admin_token": admin_token}


@router.post("/api/access/rotate")
async def rotate_access():
    overlay_token = secrets.token_urlsafe(32)
    admin_token = secrets.token_urlsafe(32)
    _set_access_tokens(overlay_token, admin_token)
    return {"enabled": True, "token": overlay_token, "admin_token": admin_token}


@router.get("/api/access/keys", dependencies=[Depends(_verify_admin_api_token)])
async def access_keys():
    app_config = _stored_config().get("app", {}) or {}
    return {"overlay_token": str(app_config.get("overlay_token") or "").strip()}


@router.post("/api/access/overlay/rotate", dependencies=[Depends(_verify_admin_api_token)])
async def rotate_overlay_access():
    token = secrets.token_urlsafe(32)
    _set_overlay_token(token)
    return {"overlay_token": token}


@router.post("/api/access/disable")
async def disable_access():
    _set_access_tokens("", "")
    return {"enabled": False}


_SECRET_MASK = "********"
_SECRET_KEYS = {
    "authorization",
}


def _is_secret_key(key: str) -> bool:
    kl = str(key).lower()
    if kl in _SECRET_KEYS:
        return True
    return any(part in kl for part in ("token", "secret", "password", "cookie", "api_key", "apikey", "authorization"))


def _mask_config(obj):
    """Копия конфига без секретов: web-клиент получает маску, а не реальные значения."""
    from app.utils.log_redact import redact_proxy_url
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            kl = str(k).lower()
            if _is_secret_key(k) and isinstance(v, str) and v:
                out[k] = _SECRET_MASK
            elif kl == "proxy_url" and isinstance(v, str):
                out[k] = redact_proxy_url(v)
            else:
                out[k] = _mask_config(v)
        return out
    if isinstance(obj, list):
        return [_mask_config(x) for x in obj]
    return obj


def _restore_masked(new, old):
    """Если клиент прислал маску вместо секрета — оставляем прежнее значение."""
    from app.utils.log_redact import redact_proxy_url
    if not isinstance(new, dict) or not isinstance(old, dict):
        return new
    for k, v in list(new.items()):
        kl = str(k).lower()
        if _is_secret_key(k) and v == _SECRET_MASK:
            new[k] = old.get(k, "")
        elif kl == "proxy_url" and isinstance(v, str) and isinstance(old.get(k), str) and v == redact_proxy_url(old[k]):
            new[k] = old[k]
        elif isinstance(v, dict):
            _restore_masked(v, old.get(k))
        elif isinstance(v, list):
            old_items = old.get(k) if isinstance(old, dict) else None
            if isinstance(old_items, list):
                for index, item in enumerate(v):
                    if not isinstance(item, dict):
                        continue
                    old_item = None
                    item_id = item.get("id")
                    if item_id:
                        old_item = next(
                            (candidate for candidate in old_items
                             if isinstance(candidate, dict) and candidate.get("id") == item_id),
                            None,
                        )
                    elif "key" in item:
                        old_item = next(
                            (candidate for candidate in old_items
                             if isinstance(candidate, dict) and candidate.get("key") == item["key"]),
                            None,
                        )
                    if old_item is not None:
                        _restore_masked(item, old_item)
    return new


def _platform_type(platform: str) -> str:
    return platform.lower().split("__", 1)[0]


class StreamUpdate(BaseModel):
    platform: str | None = None
    title: str | None = None
    game: str | None = None


class ChatSendMessageRequest(BaseModel):
    platform: str
    text: str
    reply_to: str | None = None


class ChatSendGlobalRequest(BaseModel):
    text: str


class ChatModerateRequest(BaseModel):
    platform: str
    target_id: str
    reason: str = ""
    duration: int | None = None


class ConfigRequest(BaseModel):
    config: dict
    ui_preferences: dict | None = None


class ProfileRequest(BaseModel):
    name: str
    new_name: str | None = None
    source_name: str | None = None


class AuthRequest(BaseModel):
    platform: str


class FavoriteRequest(BaseModel):
    game: str


class UserCreateRequest(BaseModel):
    display_name: str
    role: str = "viewer"
    color: str = "#89b4fa"
    platform: str | None = None
    platform_user_id: str | None = None
    platform_username: str = ""


class UserUpdateRequest(BaseModel):
    display_name: str | None = None
    role: str | None = None
    color: str | None = None


class UserIdentityRequest(BaseModel):
    platform: str
    platform_user_id: str
    platform_username: str = ""


class PlatformToggleRequest(BaseModel):
    enabled: bool


class StreamCreateRequest(BaseModel):
    title: str
    game: str = ""
    description: str = ""
    stream_id: str | None = None
    latency: str = "ultraLow"
    is_shorts: bool = False
    is_adult: bool = False
    is_hidden: bool = False


class StreamEditRequest(BaseModel):
    title: str | None = None
    game: str | None = None
    description: str | None = None
    privacy: str | None = None
    is_adult: bool | None = None
    is_hidden: bool | None = None


def _validate_user_fields(display_name: str | None, role: str | None, color: str | None) -> None:
    if display_name is not None and not display_name.strip():
        raise HTTPException(status_code=400, detail="Отображаемый ник не может быть пустым.")
    if display_name is not None and len(display_name.strip()) > 80:
        raise HTTPException(status_code=400, detail="Отображаемый ник не должен быть длиннее 80 символов.")
    if role is not None and (not role.strip() or len(role.strip()) > 32):
        raise HTTPException(status_code=400, detail="Роль должна содержать от 1 до 32 символов.")
    if color is not None and not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        raise HTTPException(status_code=400, detail="Цвет должен быть задан в формате #RRGGBB.")


def _normalize_user_identity(platform: str, platform_user_id: str) -> tuple[str, str]:
    normalized_platform = platform.strip().lower().split("__", 1)[0]
    normalized_id = platform_user_id.strip()
    if not re.fullmatch(r"[a-z0-9_-]{1,64}", normalized_platform):
        raise HTTPException(status_code=400, detail="Неверный идентификатор платформы.")
    if not normalized_id or len(normalized_id) > 160:
        raise HTTPException(status_code=400, detail="Идентификатор пользователя должен содержать 1–160 символов.")
    return normalized_platform, normalized_id


def _invalidate_user_profile_cache() -> None:
    from app.ui.web.server import get_core_app
    core_app = get_core_app()
    if core_app:
        core_app._user_profile_cache.clear()


@router.get("/api/users")
async def get_users():
    return {"users": await asyncio.to_thread(db.db_manager.list_users)}


@router.post("/api/users")
async def create_user(req: UserCreateRequest):
    _validate_user_fields(req.display_name, req.role, req.color)
    identity = None
    if req.platform is not None or req.platform_user_id is not None:
        if req.platform is None or req.platform_user_id is None:
            raise HTTPException(status_code=400, detail="Для связки аккаунта укажите платформу и ID пользователя.")
        identity = _normalize_user_identity(req.platform, req.platform_user_id)
    display_name = req.display_name.strip()
    role = req.role.strip()
    user = await asyncio.to_thread(db.db_manager.create_user, display_name, role, req.color)
    if identity:
        platform, platform_user_id = identity
        try:
            user = await asyncio.to_thread(
                db.db_manager.add_user_identity,
                user["id"],
                platform,
                platform_user_id,
                req.platform_username.strip()[:120],
            )
        except sqlite3.IntegrityError:
            await asyncio.to_thread(db.db_manager.delete_user, user["id"])
            raise HTTPException(status_code=409, detail="Этот аккаунт уже связан с другим пользователем.")
    _invalidate_user_profile_cache()
    return {"user": user}


@router.patch("/api/users/{user_id}")
async def update_user(user_id: str, req: UserUpdateRequest):
    fields = req.model_dump(exclude_unset=True)
    if any(value is None for value in fields.values()):
        raise HTTPException(status_code=400, detail="Поля профиля не могут быть null.")
    _validate_user_fields(fields.get("display_name"), fields.get("role"), fields.get("color"))
    fields = {key: value.strip() if key in {"display_name", "role"} else value for key, value in fields.items()}
    user = await asyncio.to_thread(db.db_manager.update_user, user_id, fields)
    if not user:
        raise HTTPException(status_code=404, detail="Пользователь не найден.")
    _invalidate_user_profile_cache()
    return {"user": user}


@router.delete("/api/users/{user_id}")
async def delete_user(user_id: str):
    if not await asyncio.to_thread(db.db_manager.delete_user, user_id):
        raise HTTPException(status_code=404, detail="Пользователь не найден.")
    _invalidate_user_profile_cache()
    return {"success": True}


@router.post("/api/users/{user_id}/identities")
async def add_user_identity(user_id: str, req: UserIdentityRequest):
    platform, platform_user_id = _normalize_user_identity(req.platform, req.platform_user_id)
    try:
        user = await asyncio.to_thread(
            db.db_manager.add_user_identity,
            user_id,
            platform,
            platform_user_id,
            req.platform_username.strip()[:120],
        )
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=409, detail="Этот аккаунт уже связан с другим пользователем.")
    if not user:
        raise HTTPException(status_code=404, detail="Пользователь не найден.")
    _invalidate_user_profile_cache()
    return {"user": user}


@router.delete("/api/users/{user_id}/identities/{identity_id}")
async def remove_user_identity(user_id: str, identity_id: int):
    if not await asyncio.to_thread(db.db_manager.remove_user_identity, user_id, identity_id):
        raise HTTPException(status_code=404, detail="Связанный аккаунт не найден.")
    _invalidate_user_profile_cache()
    return {"user": await asyncio.to_thread(db.db_manager.get_user, user_id)}


@router.get("/api/status")
async def get_status():
    from app.ui.web.server import get_core_app
    core_app = get_core_app()
    if not core_app:
        return {}
    statuses = {}
    configured_platforms = core_app.config.get("platforms", {}) or {}
    for name, platform_config in configured_platforms.items():
        plugin = core_app.plugin_manager.get(name)
        enabled = plugin.enabled if plugin else bool((platform_config or {}).get("enabled", True))
        if not enabled:
            continue
        status = dict(core_app.platform_status.get(name, {
            "platform": name,
            "is_live": False,
            "viewers": 0,
            "title": "",
            "game": "",
            "custom_status": "⏳ ОЖИДАНИЕ" if plugin else "⚠️ ПЛАГИН НЕ ЗАГРУЖЕН",
        }))
        if not plugin:
            status["error"] = "Плагин не загружен; проверьте лог приложения и зависимости."
        statuses[name] = status
    return statuses


@router.get("/api/platforms")
async def get_platforms():
    """Возвращает список активных платформ."""
    from app.ui.web.server import get_core_app
    core_app = get_core_app()
    if not core_app:
        return {"platforms": []}

    platforms = []
    configured_platforms = core_app.config.get("platforms", {}) or {}
    for name, platform_config in configured_platforms.items():
        plugin = core_app.plugin_manager.get(name)
        platform_type = name.lower().split("__", 1)[0]
        platform_config = platform_config or {}
        broadcast_id = platform_config.get("broadcast_id")
        if platform_type == "youtube":
            broadcast_id = getattr(plugin, "broadcast_id", None) or broadcast_id
        configured_color = str(
            platform_config.get("brand_color")
            or platform_config.get("color")
            or getattr(plugin, "brand_color", "")
        )
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", configured_color):
            configured_color = ""
        channel = (
            (getattr(plugin, "channel_slug", "") if plugin else "")
            or (getattr(plugin, "owner_id", "") if plugin else "")
            or platform_config.get("channel_id", "")
            or platform_config.get("channel", "")
            or broadcast_id
            or ""
        )
        label = (
            platform_config.get("display_name")
            or platform_config.get("name")
            or (getattr(plugin, "display_name", name) if plugin else name)
        )
        platforms.append({
            "name": name,
            "label": label,
            "color": configured_color,
            "enabled": plugin.enabled if plugin else bool(platform_config.get("enabled", True)),
            "channel": channel,
            "broadcast_id": broadcast_id,
            "load_error": not bool(plugin),
            "preview_url": get_platform_preview_url(
                platform_type,
                channel,
                broadcast_id or "",
                plugin.enabled if plugin else bool(platform_config.get("enabled", True)),
                core_app.platform_status.get(name, {}),
            ),
        })
    return {"platforms": platforms}


@router.post("/api/platforms/{platform}/enabled")
async def set_platform_enabled(platform: str, req: PlatformToggleRequest):
    from app.ui.web.server import get_core_app
    core_app = get_core_app()
    plugin = core_app.plugin_manager.get(platform) if core_app else None
    if not core_app or (not plugin and platform.lower() not in (core_app.config.get("platforms", {}) or {})):
        raise HTTPException(status_code=404, detail=f"Платформа {platform} не найдена")

    config = core_app.config.setdefault("platforms", {}).setdefault(platform.lower(), {})
    config["enabled"] = req.enabled
    core_app.update_app_config(core_app.config)
    profile_manager.save_current_profile_config(core_app.config)
    return {"platform": platform, "enabled": plugin.enabled if plugin else req.enabled}


@router.get("/api/config")
async def get_config():
    from app.ui.web.server import get_core_app
    core_app = get_core_app()
    if not core_app:
        raise HTTPException(status_code=503, detail="StreamTail ядро недоступно")
    from app.utils import theme_manager
    return {
        "config": _mask_config(core_app.config),
        "profiles": list(profile_manager.get_all_profiles().keys()),
        "active_profile": profile_manager.get_active_profile_name(),
        "ui_preferences": {
            "hide_to_tray": db.get_setting("hide_to_tray", True),
            "hide_from_capture": db.get_setting("hide_from_capture", False),
            "theme_name": db.get_setting("theme_name", theme_manager.get_current_theme_name()),
        },
        "themes": list(theme_manager.THEMES),
    }


@router.put("/api/config")
async def update_config(req: ConfigRequest):
    from app.ui.web.server import get_core_app
    core_app = get_core_app()
    if not core_app:
        raise HTTPException(status_code=503, detail="StreamTail ядро недоступно")
    credentials = req.config.get("credentials", [])
    if not isinstance(credentials, list) or len(credentials) > 100:
        raise HTTPException(status_code=400, detail="Credentials должны быть списком не более чем из 100 записей.")
    credential_ids = set()
    credential_platforms = {}
    supported_credential_platforms = {
        "twitch", "youtube", "kick", "livevk", "goodgame", "rutube",
    }
    for item in credentials:
        if not isinstance(item, dict):
            raise HTTPException(status_code=400, detail="Каждая запись credentials должна быть объектом.")
        credential_id = str(item.get("id") or "").strip()
        credential_platform = str(item.get("platform") or "").lower().strip()
        secret = item.get("secret", "")
        client_id = item.get("client_id", "")
        client_secret = item.get("client_secret", "")
        if (
            not credential_id or len(credential_id) > 128
            or credential_id in credential_ids
            or credential_platform not in supported_credential_platforms
            or not isinstance(secret, str) or len(secret) > 65536
            or not isinstance(client_id, str) or len(client_id) > 4096
            or not isinstance(client_secret, str) or len(client_secret) > 65536
            or bool(client_id.strip()) != bool(client_secret.strip())
            or not (secret.strip() or client_id.strip())
        ):
            raise HTTPException(status_code=400, detail="Некорректная или повторяющаяся запись credentials.")
        credential_ids.add(credential_id)
        credential_platforms[credential_id] = credential_platform
    for platform_name, platform_config in (req.config.get("platforms", {}) or {}).items():
        if not isinstance(platform_config, dict):
            continue
        platform_type = _platform_type(platform_name)
        for key in ("credential_id", "chat_credential_id"):
            selected_id = str(platform_config.get(key) or "").strip()
            if selected_id and credential_platforms.get(selected_id) != platform_type:
                raise HTTPException(
                    status_code=400,
                    detail=f"{platform_name}.{key} должен ссылаться на credentials той же платформы.",
                )
    donations = req.config.get("donations", {})
    if not isinstance(donations, dict):
        raise HTTPException(status_code=400, detail="Настройки донатов должны быть объектом.")
    if "enabled" in donations and not isinstance(donations["enabled"], bool):
        raise HTTPException(status_code=400, detail="Параметр donations.enabled должен быть boolean.")
    if "token" in donations and (not isinstance(donations["token"], str) or len(donations["token"]) > 4096):
        raise HTTPException(status_code=400, detail="API-токен DonationAlerts имеет неверный формат.")
    if donations.get("enabled") and not (
        str(donations.get("token") or "").strip()
        or bool(get_token("donationalerts"))
        or (str(donations.get("client_id") or "").strip() and str(donations.get("client_secret") or "").strip())
    ):
        raise HTTPException(
            status_code=400,
            detail="Для включения DonationAlerts авторизуйте OAuth-приложение или укажите OAuth access token.",
        )
    if isinstance(donations.get("minimum_amount", 0), bool):
        raise HTTPException(status_code=400, detail="Минимальная сумма доната должна быть числом.")
    try:
        minimum_donation = float(donations.get("minimum_amount", 0))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Минимальная сумма доната должна быть числом.")
    if not math.isfinite(minimum_donation) or minimum_donation < 0:
        raise HTTPException(status_code=400, detail="Минимальная сумма доната должна быть конечным числом не меньше нуля.")
    for key in ("show_amount", "show_message", "read_message"):
        if key in donations and not isinstance(donations[key], bool):
            raise HTTPException(status_code=400, detail=f"Параметр donations.{key} должен быть boolean.")
    if req.ui_preferences is not None:
        from app.utils import theme_manager
        preferences = req.ui_preferences
        for key in ("hide_to_tray", "hide_from_capture"):
            if key in preferences and not isinstance(preferences[key], bool):
                raise HTTPException(status_code=400, detail=f"Параметр {key} должен быть boolean.")
        if "hide_to_tray" in preferences:
            db.set_setting("hide_to_tray", preferences["hide_to_tray"])
        if "hide_from_capture" in preferences:
            db.set_setting("hide_from_capture", preferences["hide_from_capture"])
        if "theme_name" in preferences:
            theme_name = preferences["theme_name"]
            if not isinstance(theme_name, str) or theme_name not in theme_manager.THEMES:
                raise HTTPException(status_code=400, detail="Неизвестная тема оформления.")
            db.set_setting("theme_name", theme_name)

    _restore_masked(req.config, core_app.config)
    old_platforms = core_app.config.get("platforms", {})
    new_platforms = req.config.get("platforms", {})
    restart_keys = {
        "twitch": ("channel", "proxy_url"),
        "youtube": ("broadcast_id", "channel", "proxy_url"),
        "kick": ("channel", "token", "proxy_url", "credential_id", "chat_credential_id"),
        "goodgame": ("channel", "proxy_url"),
        "livevk": ("owner_id", "token", "proxy_url", "credential_id", "chat_credential_id"),
        "rutube": ("channel_id", "broadcast_id", "token", "proxy_url", "credential_id", "chat_credential_id"),
    }
    changed_platforms = [
        name for name in set(old_platforms) | set(new_platforms)
        if (
            (old_platforms.get(name, {}) or {}) != (new_platforms.get(name, {}) or {})
            if name.lower().split("__", 1)[0] == "custom"
            else any(
                (old_platforms.get(name, {}) or {}).get(key) != (new_platforms.get(name, {}) or {}).get(key)
                for key in restart_keys.get(name.lower().split("__", 1)[0], ())
            )
        )
    ]
    old_credentials = {
        str(item.get("id")): item
        for item in core_app.config.get("credentials", [])
        if isinstance(item, dict) and item.get("id")
    }
    new_credentials = {str(item["id"]): item for item in credentials}
    changed_credential_ids = {
        credential_id
        for credential_id in set(old_credentials) | set(new_credentials)
        if old_credentials.get(credential_id) != new_credentials.get(credential_id)
    }

    def first_credential_id(items: list, platform_type: str) -> str:
        return next(
            (
                str(item.get("id"))
                for item in items
                if isinstance(item, dict)
                and str(item.get("platform", "")).lower() == platform_type
                and str(item.get("secret", "")).strip()
            ),
            "",
        )

    for name in set(old_platforms) | set(new_platforms):
        platform_type = _platform_type(name)
        if platform_type not in supported_credential_platforms:
            continue
        old_platform = old_platforms.get(name, {}) or {}
        new_platform = new_platforms.get(name, {}) or {}
        if any(
            (
                str(old_platform.get(key) or "")
                or first_credential_id(core_app.config.get("credentials", []), platform_type)
            ) != (
                str(new_platform.get(key) or "")
                or first_credential_id(credentials, platform_type)
            )
            or str(old_platform.get(key) or "") in changed_credential_ids
            or str(new_platform.get(key) or "") in changed_credential_ids
            for key in ("credential_id", "chat_credential_id")
        ):
            if name not in changed_platforms:
                changed_platforms.append(name)
    core_app.update_app_config(req.config)
    profile_manager.save_current_profile_config(core_app.config)
    if changed_platforms:
        await asyncio.gather(*(core_app.restart_platform_chat(name) for name in changed_platforms))
    return {"success": True}


@router.post("/api/profiles/switch")
async def switch_profile(req: ProfileRequest):
    from app.ui.web.server import get_core_app
    core_app = get_core_app()
    if req.name not in profile_manager.get_all_profiles():
        raise HTTPException(status_code=404, detail="Профиль не найден")
    profile_manager.set_active_profile_name(req.name)
    core_app.update_app_config(profile_manager.get_current_profile_config())
    await core_app.restart_all_chats()
    return {"success": True}


@router.post("/api/profiles")
async def create_profile(req: ProfileRequest):
    if not profile_manager.create_profile(req.name):
        raise HTTPException(status_code=400, detail="Не удалось создать профиль")
    return {"success": True}


@router.post("/api/profiles/clone")
async def clone_profile(req: ProfileRequest):
    if not req.source_name or not profile_manager.clone_profile(req.source_name, req.name):
        raise HTTPException(status_code=400, detail="Не удалось клонировать профиль")
    return {"success": True}


@router.patch("/api/profiles")
async def rename_profile(req: ProfileRequest):
    if not req.new_name or not profile_manager.rename_profile(req.name, req.new_name):
        raise HTTPException(status_code=400, detail="Не удалось переименовать профиль")
    return {"success": True}


@router.delete("/api/profiles/{name}")
async def delete_profile(name: str):
    if not profile_manager.delete_profile(name):
        raise HTTPException(status_code=400, detail="Нельзя удалить последний профиль")
    return {"success": True}


@router.get("/api/auth/status")
async def auth_status():
    return {
        name: is_token_valid(name)
        for name in ("twitch", "youtube", "livevk", "goodgame", "kick", "donationalerts")
    }


@router.post("/api/auth")
async def start_auth(req: AuthRequest):
    from app.ui.web.server import get_core_app
    from app.auth import (
        donationalerts_auth,
        twitch_auth,
        youtube_auth,
        vk_auth,
        goodgame_auth,
        kick_auth,
    )
    core_app = get_core_app()
    platform = req.platform.lower()
    module = {
        "twitch": twitch_auth, "youtube": youtube_auth, "livevk": vk_auth,
        "goodgame": goodgame_auth, "kick": kick_auth, "donationalerts": donationalerts_auth,
    }.get(platform)
    if not core_app or not module:
        raise HTTPException(status_code=400, detail="OAuth для этой платформы не поддерживается")
    config = (
        core_app.config.get("donations", {})
        if platform == "donationalerts"
        else core_app.config.get("platforms", {}).get(platform, {})
    )
    credentials = core_app.config.get("credentials", [])
    credential_id = str(config.get("credential_id") or "").strip()
    credential = next(
        (
            item for item in credentials
            if isinstance(item, dict)
            and str(item.get("id") or "") == credential_id
            and str(item.get("platform") or "").lower() == platform
        ),
        None,
    )
    if not credential or not credential.get("client_id") or not credential.get("client_secret"):
        credential = next(
            (
                item for item in credentials
                if isinstance(item, dict)
                and str(item.get("platform") or "").lower() == platform
                and item.get("client_id")
                and item.get("client_secret")
            ),
            {},
        )
    client_id = (credential or {}).get("client_id") or config.get("client_id", "")
    client_secret = (credential or {}).get("client_secret") or config.get("client_secret", "")
    if not client_id or (platform != "kick" and not client_secret):
        raise HTTPException(status_code=400, detail="Сначала заполните client_id и client_secret в настройках")
    success = await module.authenticate(client_id, client_secret)
    if success and platform == "donationalerts":
        await core_app.donation_service.configure(core_app.config.get("donations", {}))
    result = {"success": success}
    if success and platform == "youtube":
        plugin = core_app.plugin_manager.get("youtube")
        try:
            broadcasts = await plugin.get_broadcasts()
            result.update({"api_check": "ok", "broadcasts_count": len(broadcasts)})
        except Exception as exc:
            from app.utils.log_redact import redact
            api_error = redact(str(exc))[:1000]
            logger.error(f"YouTube authorization succeeded but Data API check failed: {api_error}")
            result.update({"api_check": "failed", "api_error": api_error})
    return result


@router.get("/api/announcements")
async def announcement(title: str = "", game: str = ""):
    from app.ui.web.server import get_core_app
    from app.services.announcement_service import AnnouncementService
    core_app = get_core_app()
    if not core_app:
        raise HTTPException(status_code=503, detail="StreamTail ядро недоступно")
    service = AnnouncementService(core_app.plugin_manager, core_app.config)
    return {"text": service.generate_announcement_text(title, game)}


@router.post("/api/announcements/telegram")
async def send_telegram(req: ChatSendGlobalRequest):
    from app.ui.web.server import get_core_app
    from app.services.announcement_service import AnnouncementService
    core_app = get_core_app()
    service = AnnouncementService(core_app.plugin_manager, core_app.config)
    ok, message = await service.send_telegram_post(req.text)
    return {"success": ok, "message": message}


@router.post("/api/announcements/discord")
async def send_discord(req: ChatSendGlobalRequest):
    from app.ui.web.server import get_core_app
    from app.services.announcement_service import AnnouncementService
    core_app = get_core_app()
    service = AnnouncementService(core_app.plugin_manager, core_app.config)
    ok, message = await service.send_discord_webhook(req.text)
    return {"success": ok, "message": message}


@router.post("/api/tts/clear")
async def clear_tts():
    from app.ui.web.server import get_core_app
    core_app = get_core_app()
    core_app.tts_service.clear_queue()
    return {"success": True}


@router.get("/api/tts/devices")
async def get_tts_devices():
    from app.services.tts_service import get_output_audio_devices
    return {"devices": get_output_audio_devices()}


@router.get("/api/tts/voices")
async def get_tts_voices():
    from app.services.tts_service import EDGE_TTS_AVAILABLE, edge_tts
    if not EDGE_TTS_AVAILABLE:
        return {"voices": []}
    voices = await edge_tts.list_voices()
    return {
        "voices": [
            {
                "name": voice["ShortName"],
                "locale": voice.get("Locale", ""),
                "gender": voice.get("Gender", ""),
            }
            for voice in voices
            if voice.get("ShortName")
        ]
    }


@router.post("/api/tts/test")
async def test_tts():
    from app.ui.web.server import get_core_app
    from app.services.tts_service import TTS_AVAILABLE
    core_app = get_core_app()
    if not core_app:
        raise HTTPException(status_code=503, detail="StreamTail ядро недоступно")
    if not TTS_AVAILABLE:
        raise HTTPException(
            status_code=503,
            detail="Для озвучки установите sounddevice, soundfile и хотя бы один движок: edge-tts или gTTS.",
        )
    await core_app.tts_service.speak_test(custom_settings=core_app.config.get("tts", {}))
    return {"success": True}


@router.get("/api/games/search")
async def search_games(query: str = ""):
    from app.ui.web.server import get_core_app
    core_app = get_core_app()
    if not core_app:
        raise HTTPException(status_code=503, detail="StreamTail ядро недоступно")
    return {"games": await core_app.game_service.search_games(query)}


@router.post("/api/games/favorites")
async def add_favorite(req: FavoriteRequest):
    from app.ui.web.server import get_core_app
    core_app = get_core_app()
    if not core_app:
        raise HTTPException(status_code=503, detail="StreamTail ядро недоступно")
    return {"success": core_app.game_service.add_favorite(req.game)}


@router.get("/api/logs")
async def get_logs(lines: int = 200):
    from app.utils.paths import get_app_data_dir
    log_files = sorted((get_app_data_dir() / "logs").glob("streamtail_*.log"))
    if not log_files:
        return {"lines": []}
    content = log_files[-1].read_text(encoding="utf-8", errors="replace").splitlines()
    return {"lines": content[-max(1, min(lines, 1000)) :]}


@router.post("/api/update")
async def update_stream(req: StreamUpdate):
    from app.ui.web.server import get_core_app
    core_app = get_core_app()
    results = {}
    if core_app:
        platforms = [req.platform] if req.platform else [n for n, p in core_app.plugin_manager.all().items() if p.enabled]
        for p in platforms:
            if req.title:
                results[f"{p}_title"] = await core_app.stream_service.update_title(p, req.title)
            if req.game:
                results[f"{p}_game"] = await core_app.stream_service.update_game(p, req.game)
    return results


@router.get("/api/platforms/{platform}/broadcasts")
async def get_platform_broadcasts(platform: str, channel_name: str = ""):
    from app.ui.web.server import get_core_app
    core_app = get_core_app()
    plugin = core_app.plugin_manager.get(platform) if core_app else None
    if not plugin:
        raise HTTPException(status_code=404, detail="Платформа не найдена")
    if not hasattr(plugin, "get_broadcasts"):
        raise HTTPException(status_code=400, detail="Платформа не поддерживает список трансляций")
    try:
        platform_type = platform.lower().split("__", 1)[0]
        if platform_type == "youtube":
            broadcasts = await plugin.get_broadcasts(channel_name=channel_name.strip())
        else:
            broadcasts = await plugin.get_broadcasts()
        return {"broadcasts": broadcasts}
    except Exception as exc:
        logger.error(f"Не удалось загрузить трансляции {platform}: {exc!r}")
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/api/platforms/{platform}/live-streams")
async def get_platform_live_streams(platform: str):
    from app.ui.web.server import get_core_app
    core_app = get_core_app()
    plugin = core_app.plugin_manager.get(platform) if core_app else None
    if not plugin:
        raise HTTPException(status_code=404, detail="Платформа не найдена")
    if not hasattr(plugin, "get_live_streams"):
        return {"streams": []}
    try:
        return {"streams": await plugin.get_live_streams()}
    except Exception as exc:
        logger.error(f"Не удалось загрузить live-streams {platform}: {exc!r}")
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/api/platforms/{platform}/streams")
async def create_platform_stream(platform: str, req: StreamCreateRequest):
    from app.ui.web.server import get_core_app
    core_app = get_core_app()
    plugin = core_app.plugin_manager.get(platform) if core_app else None
    if not plugin:
        raise HTTPException(status_code=404, detail="Платформа не найдена")

    if _platform_type(platform) == "youtube":
        result = await plugin.create_stream(
            title=req.title, game=req.game or "20", description=req.description,
            stream_id=req.stream_id, latency=req.latency, is_shorts=req.is_shorts,
        )
    elif _platform_type(platform) == "rutube":
        result = await plugin.create_stream(
            title=req.title, game=req.game or "22", description=req.description,
            is_adult=req.is_adult, is_hidden=req.is_hidden,
        )
    else:
        raise HTTPException(status_code=400, detail="Создание трансляций поддерживается YouTube и RUTUBE")

    if result.get("success"):
        broadcast_id = result.get("broadcast_id")
        if _platform_type(platform) == "youtube":
            core_app.config.setdefault("platforms", {}).setdefault(plugin.instance_id, {})[
                "broadcast_id"
            ] = broadcast_id
            plugin.select_broadcast(broadcast_id)
            await core_app.restart_platform_chat(platform)
        else:
            core_app.config.setdefault("platforms", {}).setdefault(plugin.instance_id, {})["broadcast_id"] = broadcast_id
            core_app.update_app_config(core_app.config)
        profile_manager.save_current_profile_config(core_app.config)
    return result


@router.put("/api/platforms/{platform}/streams/{broadcast_id}")
async def edit_platform_stream(platform: str, broadcast_id: str, req: StreamEditRequest):
    from app.ui.web.server import get_core_app
    core_app = get_core_app()
    plugin = core_app.plugin_manager.get(platform) if core_app else None
    if not plugin or not hasattr(plugin, "edit_stream_details"):
        raise HTTPException(status_code=400, detail="Редактирование не поддерживается этой платформой")

    if _platform_type(platform) == "youtube":
        result = await plugin.edit_stream_details(
            broadcast_id,
            title=req.title,
            category_id=req.game,
            description=req.description,
            privacy=req.privacy,
        )
    elif _platform_type(platform) == "rutube":
        category_id = None
        if req.game is not None:
            if not req.game.isdigit():
                raise HTTPException(status_code=400, detail="Для RUTUBE укажите числовой ID категории")
            category_id = int(req.game)
        result = await plugin.edit_stream_details(
            broadcast_id,
            title=req.title,
            category_id=category_id,
            description=req.description,
            is_adult=req.is_adult,
            is_hidden=req.is_hidden,
        )
    else:
        raise HTTPException(status_code=400, detail="Редактирование стримов доступно только для YouTube и RUTUBE")
    return {"result": result}


@router.post("/api/platforms/{platform}/streams/{broadcast_id}/select")
async def select_platform_stream(platform: str, broadcast_id: str):
    from app.ui.web.server import get_core_app
    core_app = get_core_app()
    plugin = core_app.plugin_manager.get(platform) if core_app else None
    if not plugin:
        raise HTTPException(status_code=404, detail="Платформа не найдена")
    if _platform_type(platform) == "youtube":
        platform_config = core_app.config.setdefault("platforms", {}).setdefault(plugin.instance_id, {})
        platform_config["broadcast_id"] = broadcast_id
        plugin.select_broadcast(broadcast_id)
        await core_app.restart_platform_chat(platform)
        profile_manager.save_current_profile_config(core_app.config)
    elif _platform_type(platform) == "rutube":
        core_app.config.setdefault("platforms", {}).setdefault(plugin.instance_id, {})["broadcast_id"] = broadcast_id
        core_app.update_app_config(core_app.config)
        profile_manager.save_current_profile_config(core_app.config)
    else:
        raise HTTPException(status_code=400, detail="Выбор трансляции поддерживается YouTube и RUTUBE")
    return {"success": True}


@router.post("/api/platforms/{platform}/streams/{action}")
async def stream_action(platform: str, action: str):
    from app.ui.web.server import get_core_app
    core_app = get_core_app()
    if not core_app:
        raise HTTPException(status_code=503, detail="StreamTail ядро недоступно")
    if action == "publish":
        result = await core_app.stream_service.publish_stream(platform)
    elif action == "stop":
        result = await core_app.stream_service.stop_stream(platform)
    else:
        raise HTTPException(status_code=404, detail="Неизвестное действие")
    return {"result": result}


@router.post("/api/platforms/{platform}/thumbnail")
async def upload_platform_thumbnail(
    platform: str,
    request: Request,
    filename: str = Query("cover.jpg"),
    broadcast_id: str | None = Query(None),
):
    import tempfile
    from pathlib import Path
    from app.ui.web.server import get_core_app
    core_app = get_core_app()
    plugin = core_app.plugin_manager.get(platform) if core_app else None
    if not plugin:
        raise HTTPException(status_code=404, detail="Платформа не найдена")
    suffix = Path(filename).suffix.lower()
    if suffix not in {".jpg", ".jpeg", ".png"}:
        raise HTTPException(status_code=400, detail="Поддерживаются JPG и PNG")
    content = await request.body()
    if not content or len(content) > 10 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Файл пустой или больше 10 МБ")
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as temp_file:
        temp_file.write(content)
        temp_path = temp_file.name
    try:
        if broadcast_id and _platform_type(platform) == "youtube":
            await plugin._ensure_token_valid()
            result = await plugin.api_client.upload_thumbnail_image(broadcast_id, temp_path)
        else:
            result = await core_app.stream_service.upload_thumbnail(platform, temp_path)
    finally:
        Path(temp_path).unlink(missing_ok=True)
    return {"result": result}


# ── Эндпоинты чата и модерации ──

@router.post("/api/chat/send")
async def send_chat_message(req: ChatSendMessageRequest):
    """Отправка сообщения на конкретную платформу (с поддержкой ответа в тред)."""
    from app.ui.web.server import get_core_app
    core_app = get_core_app()
    if not core_app:
        raise HTTPException(status_code=503, detail="StreamTail ядро недоступно")

    platform = req.platform.lower().strip()
    success = await core_app.chat_service.send_message(
        platform=platform,
        text=req.text,
        reply_parent_id=req.reply_to
    )
    return {"success": success, "platform": platform}


@router.post("/api/chat/send_global")
async def send_global_chat_message(req: ChatSendGlobalRequest):
    """Массовая отправка сообщения во все активные стрим-чаты."""
    from app.ui.web.server import get_core_app
    core_app = get_core_app()
    if not core_app:
        raise HTTPException(status_code=503, detail="StreamTail ядро недоступно")

    await core_app.chat_service.send_global_message(req.text)
    return {"success": True}


@router.post("/api/chat/delete")
async def delete_chat_message(req: ChatModerateRequest):
    from app.ui.web.server import get_core_app
    core_app = get_core_app()
    if not core_app:
        raise HTTPException(status_code=503, detail="StreamTail ядро недоступно")

    success = await core_app.chat_service.delete_message(req.platform.lower(), req.target_id)
    return {"success": success}


@router.post("/api/chat/timeout")
async def timeout_user(req: ChatModerateRequest):
    from app.ui.web.server import get_core_app
    core_app = get_core_app()
    if not core_app:
        raise HTTPException(status_code=503, detail="StreamTail ядро недоступно")

    duration = req.duration or 600
    success = await core_app.chat_service.ban_user(
        req.platform.lower(), req.target_id, reason=req.reason, duration=duration
    )
    return {"success": success, "duration": duration}


@router.post("/api/chat/ban")
async def ban_user(req: ChatModerateRequest):
    from app.ui.web.server import get_core_app
    core_app = get_core_app()
    if not core_app:
        raise HTTPException(status_code=503, detail="StreamTail ядро недоступно")

    success = await core_app.chat_service.ban_user(
        req.platform.lower(), req.target_id, reason=req.reason
    )
    return {"success": success}
