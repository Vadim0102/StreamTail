import asyncio
import re
import time
from collections import OrderedDict
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlparse

from app.utils import http_client


_ID_PATTERN = re.compile(r"^\d{4,22}$")
_MEDIA_PATTERN = re.compile(r"^https://media\d*\.tenor\.com/[^\s\"'<>]+$")
_COMMAND_PATTERN = re.compile(r"^/tenor\s+(\d{4,22})$", re.IGNORECASE)
_MEDIA_KEYS = ("og:video:secure_url", "og:video", "twitter:player:stream")


class _MetaParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.values: dict[str, str] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "meta":
            return
        values = {key.lower(): value for key, value in attrs if value is not None}
        key = values.get("property") or values.get("name")
        content = values.get("content")
        if key and content is not None:
            self.values.setdefault(key, content)


class TenorService:
    def __init__(self, max_cache_size: int = 500, cache_ttl: int = 6 * 60 * 60) -> None:
        self._cache: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()
        self._max_cache_size = max_cache_size
        self._cache_ttl = cache_ttl
        self._semaphore = asyncio.Semaphore(4)

    @staticmethod
    def command_id(text: str) -> str | None:
        match = _COMMAND_PATTERN.fullmatch(str(text or "").strip())
        return match.group(1) if match else None

    @staticmethod
    def _safe_media(value: str | None) -> str | None:
        if not value or not _MEDIA_PATTERN.fullmatch(value):
            return None
        return value

    async def resolve(self, gif_id: str) -> dict[str, Any]:
        if not _ID_PATTERN.fullmatch(str(gif_id)):
            raise ValueError("Некорректный ID GIF Tenor.")

        cached = self._cache.get(gif_id)
        now = time.monotonic()
        if cached and now - cached[0] < self._cache_ttl:
            self._cache.move_to_end(gif_id)
            return dict(cached[1])

        async with self._semaphore:
            async with http_client.create_client(timeout=10.0) as client:
                url = f"https://tenor.com/view/{gif_id}"
                for _ in range(6):
                    response = await client.get(
                        url,
                        follow_redirects=False,
                        headers={
                            "Accept": "text/html",
                            "User-Agent": "Mozilla/5.0 (compatible; StreamTail/1.0)",
                        },
                    )
                    if response.status_code not in {301, 302, 303, 307, 308}:
                        break
                    redirect_url = urljoin(url, response.headers.get("location", ""))
                    parsed_redirect = urlparse(redirect_url)
                    if (
                        parsed_redirect.scheme != "https"
                        or parsed_redirect.hostname not in {"tenor.com", "www.tenor.com"}
                    ):
                        raise RuntimeError("Tenor перенаправил запрос на неожиданный адрес.")
                    url = redirect_url
                else:
                    raise RuntimeError("Слишком много перенаправлений Tenor.")
            if response.status_code != 200:
                raise RuntimeError(f"Tenor ответил HTTP {response.status_code}.")
            if len(response.content) > 8 * 1024 * 1024:
                raise RuntimeError("Страница Tenor превышает допустимый размер.")
            final_host = (urlparse(str(response.url)).hostname or "").lower()
            if final_host not in {"tenor.com", "www.tenor.com"}:
                raise RuntimeError("Tenor перенаправил запрос на неожиданный адрес.")

            parser = _MetaParser()
            parser.feed(response.text)
            meta = parser.values

        webm = None
        mp4 = None
        for key in _MEDIA_KEYS:
            media_url = self._safe_media(meta.get(key))
            if not media_url:
                continue
            if not webm and re.search(r"\.webm(?:\?|$)", media_url, re.IGNORECASE):
                webm = media_url
            if not mp4 and re.search(r"\.mp4(?:\?|$)", media_url, re.IGNORECASE):
                mp4 = media_url

        gif_hd = self._safe_media(meta.get("og:image"))
        gif = self._safe_media(meta.get("twitter:image")) or gif_hd
        if not gif and not webm and not mp4:
            raise RuntimeError(f"Не удалось найти медиа для Tenor ID {gif_id}.")

        result = {
            "id": gif_id,
            "gif": gif,
            "gif_hd": gif_hd,
            "webm": webm,
            "mp4": mp4,
            "width": self._positive_int(meta.get("og:image:width")),
            "height": self._positive_int(meta.get("og:image:height")),
            "alt": re.split(
                r"\s+(?:GIF|Sticker)",
                meta.get("og:title") or "",
                maxsplit=1,
                flags=re.IGNORECASE,
            )[0][:120],
        }
        self._cache[gif_id] = (now, result)
        self._cache.move_to_end(gif_id)
        while len(self._cache) > self._max_cache_size:
            self._cache.popitem(last=False)
        return dict(result)

    @staticmethod
    def _positive_int(value: str | None) -> int:
        try:
            return max(0, int(value or 0))
        except (TypeError, ValueError):
            return 0
