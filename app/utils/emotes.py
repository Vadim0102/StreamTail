"""Безопасная сборка и подстановка HTML-смайлов в тексте чата.

Правила:
* атрибуты <img> всегда экранируются (html.escape(..., quote=True));
* подстановка никогда не заходит внутрь уже вставленных <img ...>-тегов
  (раньше текст резался по пробелам / делался повторный str.replace, и смайлы
  вкладывались друг в друга или ломали атрибуты);
* для десктопного клиента, который сам скачивает картинки, есть белый список CDN.
"""
import html
import re
from urllib.parse import urlparse

# Разбивает строку на куски «обычный текст» / «<img ...>» (теги остаются в нечётных позициях).
_IMG_SPLIT_RE = re.compile(r"(<img\b[^>]*>)", re.IGNORECASE)
_WS_SPLIT_RE = re.compile(r"(\s+)")

# CDN, с которых разрешено подгружать смайлы (web UI, OBS-оверлей и desktop используют один список).
ALLOWED_EMOTE_DOMAINS = (
    "static-cdn.jtvnw.net",
    "cdn.7tv.app",
    "cdn.betterttv.net",
    "cdn.frankerfacez.com",
    "static.frankerfacez.com",
    "static.goodgame.ru",
    "live.vkvideo.ru",
    "vkuserlive.ru",
    "userapi.com",
    "vk.com",
    "ytimg.com",
    "googleusercontent.com",
    "ggpht.com",
    "files.kick.com",
    "kick.com",
    "media.tenor.com",
)


def is_allowed_emote_url(url: str) -> bool:
    """True, только если URL — https и хост входит в белый список CDN смайлов."""
    try:
        parsed = urlparse(str(url or "").strip())
        host = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or not host:
            return False
        return any(host == d or host.endswith("." + d) for d in ALLOWED_EMOTE_DOMAINS)
    except Exception:
        return False


def build_emote_img(url: str, name: str) -> str:
    """Собирает <img> для смайла с экранированными атрибутами."""
    safe_url = html.escape(str(url or ""), quote=True)
    safe_name = html.escape(str(name or "").strip().strip(":"), quote=True)
    return f'<img src="{safe_url}" class="chat-emote" alt=":{safe_name}:" title="{safe_name}">'


def replace_emote_words(text: str, emote_map: dict) -> str:
    """Заменяет целые слова-смайлы (7TV/BTTV/FFZ) на <img>, не трогая уже готовые теги."""
    if not text or not emote_map:
        return text
    out = []
    for i, chunk in enumerate(_IMG_SPLIT_RE.split(text)):
        if i % 2 == 1:  # готовый <img>
            out.append(chunk)
            continue
        for token in _WS_SPLIT_RE.split(chunk):
            url = emote_map.get(token) if token and not token.isspace() else None
            out.append(build_emote_img(url, token) if url else token)
    return "".join(out)


def replace_emote_substrings(text: str, emote_map: dict) -> str:
    """Заменяет вхождения имён смайлов (в т.ч. ':name:') за один проход вне <img>-тегов.

    Длинные имена имеют приоритет; вставленный <img> повторно не обрабатывается.
    """
    if not text or not emote_map:
        return text
    keys = [k for k in emote_map if k]
    if not keys:
        return text
    pattern = re.compile("|".join(re.escape(k) for k in sorted(keys, key=len, reverse=True)))
    out = []
    for i, chunk in enumerate(_IMG_SPLIT_RE.split(text)):
        if i % 2 == 1:
            out.append(chunk)
        else:
            out.append(pattern.sub(lambda m: build_emote_img(emote_map[m.group(0)], m.group(0)), chunk))
    return "".join(out)
