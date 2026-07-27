import re
import urllib.parse

# Регулярное выражение для поиска ссылок HTTP/HTTPS
URL_REGEX = re.compile(r'https?://[^\s<>"]+', re.IGNORECASE)


def clean_redirect_links(text: str) -> str:
    """
    Автоматически извлекает оригинальные целевые URL из ссылок-редиректов
    YouTube, VK, Steam, Facebook, Odnoklassniki и любых универсальных сервисов перенаправления.
    """
    if not text or "http" not in text:
        return text

    def _unredirect_single_url(url: str) -> str:
        # Сохраняем знаки препинания в конце ссылки (если они попали в регулярку)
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

            # 1. YouTube redirect (youtube.com/redirect?q=...)
            if ("youtube.com" in domain or "youtu.be" in domain) and path == "/redirect":
                target = qs.get("q", [None])[0]

            # 2. VK redirect (vk.com/away.php?to=...)
            elif "vk.com" in domain and path == "/away.php":
                target = qs.get("to", [None])[0]

            # 3. Steam redirect (steamcommunity.com/linkfilter/?url=...)
            elif "steamcommunity.com" in domain and path == "/linkfilter":
                target = qs.get("url", [None])[0]

            # 4. Facebook redirect (facebook.com/l.php?u=...)
            elif "facebook.com" in domain and path in ("/l.php", "/l"):
                target = qs.get("u", [None])[0]

            # 5. Odnoklassniki redirect (ok.ru/dk?cmd=OutLink&to=...)
            elif "ok.ru" in domain and path == "/dk":
                target = qs.get("to", [None])[0]

            # 6. Универсальный рекурсивный поиск параметров редиректа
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
                    # Рекурсивно раскрываем, если ссылка содержит вложенный редирект
                    return _unredirect_single_url(unquoted) + trailing_punct
        except Exception:
            pass

        return url + trailing_punct

    def replace_match(match: re.Match) -> str:
        return _unredirect_single_url(match.group(0))

    return URL_REGEX.sub(replace_match, text)
