import re
from urllib.parse import urlsplit


_PREVIEW_HOSTS = (
    "static-cdn.jtvnw.net",
    "i.ytimg.com",
    "img.youtube.com",
    "files.kick.com",
    "images.kick.com",
    "live.vkvideo.ru",
    "rutube.ru",
    "goodgame.ru",
)


def get_platform_preview_url(
    platform_type: str,
    channel: str,
    broadcast_id: str,
    enabled: bool,
    status: dict,
) -> str:
    if not enabled or not isinstance(status, dict) or not status.get("is_live"):
        return ""

    thumbnail_url = status.get("thumbnail_url")
    if isinstance(thumbnail_url, str):
        try:
            parsed = urlsplit(thumbnail_url)
            host = (parsed.hostname or "").lower()
            if (
                parsed.scheme == "https"
                and parsed.username is None
                and parsed.password is None
                and parsed.port is None
                and any(host == allowed or host.endswith(f".{allowed}") for allowed in _PREVIEW_HOSTS)
            ):
                return thumbnail_url
        except ValueError:
            pass

    platform_type = str(platform_type).lower()
    if platform_type == "twitch":
        channel = str(channel or "").strip().lower()
        if re.fullmatch(r"[a-z0-9_]{1,25}", channel):
            return f"https://static-cdn.jtvnw.net/previews-ttv/live_user_{channel}-320x180.jpg"
    elif platform_type == "youtube":
        broadcast_id = str(broadcast_id or "")
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", broadcast_id):
            return f"https://i.ytimg.com/vi/{broadcast_id}/hqdefault.jpg"

    return ""
