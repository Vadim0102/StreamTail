import re
import urllib.parse

URL_REGEX = re.compile(r'https?://[^\s<>"]+', re.IGNORECASE)


def is_chat_command(text: str, prefixes: str | list[str] | tuple[str, ...]) -> bool:
    value = (text or "").lstrip()
    if not value:
        return False
    if isinstance(prefixes, str):
        candidates = (
            [part.strip() for part in prefixes.split(",") if part.strip()]
            if "," in prefixes
            else list(prefixes)
        )
    elif isinstance(prefixes, (list, tuple)):
        candidates = [str(prefix) for prefix in prefixes if prefix]
    else:
        candidates = list(str(prefixes or ""))
    return any(value.startswith(prefix) for prefix in candidates)


def clean_redirect_links(text: str) -> str:
    """
    Автоматически извлекает оригинальные целевые URL из ссылок-редиректов
    (YouTube, VK, Steam, Facebook, OK и др.) с защитой от циклических редиректов.
    """
    if not text or "http" not in text:
        return text

    def _unredirect_single_url(url: str, depth: int = 0, max_depth: int = 5, visited: set = None) -> str:
        if visited is None:
            visited = set()

        if depth >= max_depth or url in visited:
            return url

        visited.add(url)
        trailing_punct = ""
        while url and url[-1] in ".,;)]!?":
            trailing_punct = url[-1] + trailing_punct
            url = url[:-1]

        try:
            parsed = urllib.parse.urlparse(url)
            domain = parsed.netloc.lower()
            path = parsed.path.lower().rstrip("/")
            qs = urllib.parse.parse_qs(parsed.query)

            target = None

            if ("youtube.com" in domain or "youtu.be" in domain) and path == "/redirect":
                target = qs.get("q", [None])[0]
            elif "vk.com" in domain and path == "/away.php":
                target = qs.get("to", [None])[0]
            elif "steamcommunity.com" in domain and path == "/linkfilter":
                target = qs.get("url", [None])[0]
            elif "facebook.com" in domain and path in ("/l.php", "/l"):
                target = qs.get("u", [None])[0]
            elif "ok.ru" in domain and path == "/dk":
                target = qs.get("to", [None])[0]
            else:
                for param in ("q", "to", "url", "target", "dest", "destination", "redirect", "u", "out", "link"):
                    if param in qs and qs[param]:
                        val = qs[param][0]
                        unquoted_val = urllib.parse.unquote(val)
                        if unquoted_val.startswith("http://") or unquoted_val.startswith("https://"):
                            target = val
                            break

            if target:
                unquoted = urllib.parse.unquote(target)
                if unquoted.startswith("http://") or unquoted.startswith("https://"):
                    return _unredirect_single_url(unquoted, depth + 1, max_depth, visited) + trailing_punct
        except Exception:
            pass

        return url + trailing_punct

    def replace_match(match: re.Match) -> str:
        return _unredirect_single_url(match.group(0))

    return URL_REGEX.sub(replace_match, text)
