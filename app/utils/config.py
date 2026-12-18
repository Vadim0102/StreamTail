import secrets

from app.utils import db
from app.core import __version__ as version


def _ensure_access_tokens(config_data: dict) -> dict:
    """Гарантирует наличие двух отдельных токенов для чтения и администрирования."""
    app_config = config_data.setdefault("app", {})
    overlay_token = str(app_config.get("overlay_token") or "").strip()
    admin_token = str(app_config.get("admin_token") or "").strip()
    if not overlay_token:
        overlay_token = secrets.token_urlsafe(32)
        app_config["overlay_token"] = overlay_token
    if not admin_token:
        # До явной ротации сохраняем совместимость со старой настройкой с общим токеном.
        admin_token = overlay_token
        app_config["admin_token"] = admin_token
    remote_url = str(app_config.get("remote_overlay_url") or "").strip()
    if not remote_url or "pub.cmdev.pw" in remote_url.lower():
        app_config["remote_overlay_url"] = "https://vadim0102.github.io/StreamTail/overlay.html"
    return config_data


def load_config() -> dict:
    default_config = {
        "app": {
            "check_interval": 15,
            "version": version,
            "proxy_url": "",
            "overlay_token": "",
            "admin_token": "",
            "remote_overlay_url": "https://vadim0102.github.io/StreamTail/overlay.html",
        },
        "favorites": {"games": ["Just Chatting", "Разговоры", "Игры", "Retro"]},
        "credentials": [],
        "platforms": {
            "twitch": {"enabled": True, "client_id": "", "client_secret": "", "channel": ""},
            "youtube": {"enabled": True, "client_id": "", "client_secret": "", "broadcast_id": ""},
            "livevk": {"enabled": True, "client_id": "", "client_secret": "", "owner_id": ""},
            "kick": {"enabled": True, "channel": "", "token": ""},
            "rutube": {"enabled": True, "channel_id": "", "token": ""},
            "goodgame": {"enabled": True, "channel": "", "client_id": "", "client_secret": ""}
        },
        "tts": {
            "enabled": False,
            "provider": "edge",
            "voice": "ru-RU-DmitryNeural",
            "rate": "+0%",
            "volume": "+0%",
            "audio_device": "По умолчанию",
            "read_author": True,
            "template": "{author} пишет: {text}",
            "max_length": 150,
            "max_queue": 10,
            "skip_bots": True,
            "skip_commands": True,
            "command_prefixes": "!./?$#",
            "skip_duplicates": True,
            "duplicate_cooldown": 15,
            "blacklisted_users": "Nightbot, StreamElements, Moobot, WizeBot, Fossabot",
            "ignored_users": [],  # Автосохраняемый второй список игнорирования ПКМ
            "regex_filter": "",
            "platforms": {},
            "platform_providers": {},
            "platform_voices": {},
        },
        "overlay": {
            "hide_commands": False,
            "command_prefixes": "!./?$#"
        },
        "chat_features": {
            "foxviewer_gifs": True,
        },
        "donations": {
            "enabled": False,
            "token": "",
            "client_id": "",
            "client_secret": "",
            "minimum_amount": 0,
            "show_amount": True,
            "show_message": True,
            "read_message": True,
        },
    }

    profiles = db.get_setting("profiles")
    active_name = db.get_setting("active_profile", "Default")
    if isinstance(profiles, dict) and active_name in profiles and isinstance(profiles[active_name], dict):
        config = _ensure_access_tokens(profiles[active_name])
        db.set_setting("app_config", config)
        db.set_setting("profiles", profiles)
        return config

    db_config = db.get_setting("app_config")
    if isinstance(db_config, dict):
        config = _ensure_access_tokens(db_config)
        db.set_setting("app_config", config)
        return config

    default_config = _ensure_access_tokens(default_config)
    db.set_setting("app_config", default_config)
    db.set_setting("profiles", {"Default": default_config})
    return default_config


def save_config(config_data: dict):
    if not isinstance(config_data, dict):
        return
    db.set_setting("app_config", config_data)
    profiles = db.get_setting("profiles")
    if isinstance(profiles, dict):
        active_name = db.get_setting("active_profile", "Default")
        profiles[active_name] = config_data
        db.set_setting("profiles", profiles)
