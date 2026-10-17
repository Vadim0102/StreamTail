import re

# Ключи query-параметров и полей ответа, которые нельзя писать в лог как есть:
# токены доступа/обновления, ключи API, пароли, служебные auth-параметры
# сторонних сервисов (например Sec-MS-GEC у Microsoft Edge TTS).
_SENSITIVE_QUERY_KEY = re.compile(
    r'(?i)\b(token|access_token|refresh_token|id_token|api[_-]?key|secret|'
    r'password|passwd|auth|authorization|jwt|gec|trustedclienttoken|'
    r'connectionid|client_secret)=([^&\s\'"]+)'
)

# JSON-пары "access_token": "xxx" внутри строк (сырые WS/HTTP-ответы)
_SENSITIVE_JSON_PAIR = re.compile(
    r'(?i)(["\'](?:access_token|refresh_token|id_token|token|api_?key|secret|client_secret|'
    r'password|passwd|authorization|cookie|session_token|oauth_token)["\']\s*:\s*)(["\'])(.*?)\2'
)

# IRC: PASS oauth:xxxx и просто oauth:xxxx
_IRC_OAUTH = re.compile(r'(?i)\b(oauth:)[a-z0-9]{10,}')

# Bearer-токены в заголовках
_BEARER = re.compile(r'(?i)\b(bearer\s+)[A-Za-z0-9._\-~+/]+=*')

# user:pass@ в начале URL (например socks5://user:pass@127.0.0.1:2080)
_URL_CREDENTIALS = re.compile(r'://([^/@\s]+):([^/@\s]+)@')

# Поля в JSON/словарях, которые нельзя выводить в лог как есть.
_SENSITIVE_DICT_KEYS = {
    "access_token", "refresh_token", "id_token", "token", "api_key",
    "apikey", "secret", "client_secret", "password", "passwd",
    "authorization", "cookie", "cookies", "session_token",
}


def redact(text) -> str:
    """
    Вычищает токены/ключи/пароли из query-параметров URL и произвольного
    текста (например, из repr() исключений сетевых библиотек, которые часто
    включают полный запрошенный URL со всеми токенами авторизации).
    """
    if text is None:
        return text
    s = str(text)
    s = _SENSITIVE_QUERY_KEY.sub(lambda m: f"{m.group(1)}=***", s)
    s = _URL_CREDENTIALS.sub(r'://***:***@', s)
    s = _SENSITIVE_JSON_PAIR.sub(lambda m: f"{m.group(1)}{m.group(2)}***{m.group(2)}", s)
    s = _IRC_OAUTH.sub(r'\1***', s)
    s = _BEARER.sub(r'\1***', s)
    return s


def redact_proxy_url(url: str) -> str:
    """Убирает логин:пароль из строки прокси перед логированием (socks5://user:pass@host:port)."""
    if not url:
        return url
    return _URL_CREDENTIALS.sub(r'://***:***@', url)


def redact_dict(data: dict) -> dict:
    """Возвращает копию словаря с замаскированными чувствительными полями — для логирования сырых ответов API без утечки токенов."""
    if not isinstance(data, dict):
        return data
    out = {}
    for k, v in data.items():
        if isinstance(k, str) and k.lower() in _SENSITIVE_DICT_KEYS:
            out[k] = "***" if v else v
        elif isinstance(v, dict):
            out[k] = redact_dict(v)
        else:
            out[k] = v
    return out
