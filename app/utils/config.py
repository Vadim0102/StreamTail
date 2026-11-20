from app.utils import db
from app.core import __version__ as version


def load_config() -> dict:
    default_config = {
        "app": {"check_interval": 15, "version": version, "proxy_url": "", "overlay_token": ""},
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
        return profiles[active_name]

    db_config = db.get_setting("app_config")
    if isinstance(db_config, dict):
        return db_config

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
