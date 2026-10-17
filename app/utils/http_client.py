import asyncio
import base64
import contextlib
import socket
import struct
import urllib.parse
from typing import AsyncGenerator

import httpx

from app.utils import db
from app.utils.logger import logger


_DISABLED_PROXY_VALUES = {"none", "-", "disabled", "откл", "0"}


def _normalize_proxy_setting(value) -> str | None:
    """Нормализуем значение прокси.

    Возвращаем:
    - None: поле пустое / не задано -> использовать системный прокси (если он есть)
    - "": явно отключён -> без прокси
    - "http://...": конкретный прокси URL
    """
    if value is None or value is False:
        return None

    value = str(value).strip()
    if not value:
        return None

    while len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
        value = value[1:-1].strip()
    if not value:
        return None
    if value.casefold() in _DISABLED_PROXY_VALUES:
        return ""
    return value


class HTTPClientManager:
    """Централизованный менеджер асинхронных HTTP-клиентов и прокси-соединений."""

    def __init__(self) -> None:
        self._shared_client: httpx.AsyncClient | None = None
        self._last_proxy_url: str | None = None
        self._lock = asyncio.Lock()

    def get_proxy_settings(self, platform: str = None) -> str | None:
        config = db.get_setting("app_config") or {}
        if platform:
            name = platform.lower()
            if name == "tts":
                tts_proxy = _normalize_proxy_setting((config.get("tts", {}) or {}).get("proxy_url", ""))
                if tts_proxy == "":
                    return ""
                if tts_proxy is not None:
                    return tts_proxy
            platforms_cfg = config.get("platforms", {}) or {}
            # Сначала точное имя инстанса (twitch__2), затем тип платформы (twitch)
            for candidate in (name, name.split("__", 1)[0]):
                platform_config = platforms_cfg.get(candidate, {}) or {}
                if "proxy_url" in platform_config:
                    proxy_url = _normalize_proxy_setting(platform_config["proxy_url"])
                    if proxy_url == "":
                        return ""
                    if proxy_url is not None:
                        return proxy_url
        app_config = config.get("app", {}) or {}
        if "proxy_url" in app_config:
            proxy_url = _normalize_proxy_setting(app_config["proxy_url"])
            if proxy_url == "":
                return ""
            return proxy_url
        return None

    async def get_client(self) -> httpx.AsyncClient:
        current_proxy = self.get_proxy_settings()
        async with self._lock:
            if (
                self._shared_client is None
                or self._shared_client.is_closed
                or current_proxy != self._last_proxy_url
            ):
                if self._shared_client and not self._shared_client.is_closed:
                    await self._shared_client.aclose()

                limits = httpx.Limits(max_keepalive_connections=50, max_connections=200)
                timeout = httpx.Timeout(25.0, connect=12.0, read=20.0, pool=15.0)

                self._shared_client = httpx.AsyncClient(
                    proxy=current_proxy or None,
                    trust_env=current_proxy != "",
                    timeout=timeout,
                    limits=limits,
                    follow_redirects=True,
                )
                self._last_proxy_url = current_proxy
            return self._shared_client

    async def close(self) -> None:
        async with self._lock:
            if self._shared_client and not self._shared_client.is_closed:
                await self._shared_client.aclose()
                self._shared_client = None

    def connect_via_proxy_sync(self, target_host: str, target_port: int, proxy_url: str) -> socket.socket:
        normalized_proxy = _normalize_proxy_setting(proxy_url)
        if normalized_proxy == "":
            raise ValueError("Прокси отключён: прямое подключение без прокси.")
        if normalized_proxy is None:
            raise ValueError(f"Некорректный адрес прокси-сервера: {proxy_url}")

        parsed = urllib.parse.urlparse(normalized_proxy)
        scheme = parsed.scheme.lower()
        proxy_host = parsed.hostname
        proxy_port = parsed.port or (1080 if "socks" in scheme else 8080)

        if not proxy_host:
            raise ValueError(f"Некорректный адрес прокси-сервера: {normalized_proxy}")

        sock = socket.create_connection((proxy_host, proxy_port), timeout=15.0)
        sock.setblocking(True)

        try:
            if "socks5" in scheme:
                self._handshake_socks5(
                    sock, target_host, target_port,
                    urllib.parse.unquote(parsed.username) if parsed.username else None,
                    urllib.parse.unquote(parsed.password) if parsed.password is not None else None,
                )
            elif "http" in scheme:
                self._handshake_http_connect(sock, target_host, target_port, parsed)
            else:
                raise ValueError(f"Неподдерживаемый протокол прокси: {scheme}")
            return sock
        except Exception as e:
            sock.close()
            raise e

    @staticmethod
    def _recv_exact(sock: socket.socket, size: int) -> bytes:
        """Читает ровно size байт (recv() может вернуть меньше, если пакет фрагментирован)."""
        buf = b""
        while len(buf) < size:
            chunk = sock.recv(size - len(buf))
            if not chunk:
                raise ConnectionError("Прокси-сервер закрыл соединение во время рукопожатия.")
            buf += chunk
        return buf

    def _handshake_socks5(
        self, sock: socket.socket, host: str, port: int,
        username: str | None = None, password: str | None = None,
    ) -> None:
        use_auth = bool(username) and password is not None
        # Предлагаем «без авторизации» (0x00) и, если есть логин, «логин/пароль» (0x02)
        if use_auth:
            sock.sendall(b"\x05\x02\x00\x02")
        else:
            sock.sendall(b"\x05\x01\x00")
        res = self._recv_exact(sock, 2)
        if res[0] != 5 or res[1] == 0xFF:
            raise ConnectionError(f"Ошибка SOCKS5 рукопожатия: {res!r}")
        if res[1] == 2:
            if not use_auth:
                raise ConnectionError("SOCKS5 прокси требует логин/пароль, а они не заданы в URL.")
            u = username.encode("utf-8")
            p = (password or "").encode("utf-8")
            if len(u) > 255 or len(p) > 255:
                raise ValueError("Слишком длинный логин или пароль SOCKS5 прокси.")
            sock.sendall(b"\x01" + bytes([len(u)]) + u + bytes([len(p)]) + p)
            auth_res = self._recv_exact(sock, 2)
            if auth_res[1] != 0:
                raise ConnectionError("SOCKS5: неверный логин или пароль прокси.")
        elif res[1] != 0:
            raise ConnectionError(f"SOCKS5: неподдерживаемый метод авторизации: {res[1]}")

        host_bytes = host.encode("utf-8")
        req = (
            struct.pack("!BBBB", 5, 1, 0, 3)
            + struct.pack("!B", len(host_bytes))
            + host_bytes
            + struct.pack("!H", port)
        )
        sock.sendall(req)

        reply = self._recv_exact(sock, 4)
        if reply[1] != 0:
            raise ConnectionError(f"SOCKS5 отклонил соединение: код {reply[1]}")

        atyp = reply[3]
        if atyp == 1:
            self._recv_exact(sock, 6)
        elif atyp == 3:
            len_b = self._recv_exact(sock, 1)
            self._recv_exact(sock, len_b[0] + 2)
        elif atyp == 4:
            self._recv_exact(sock, 18)
        else:
            raise ConnectionError(f"SOCKS5: неизвестный тип адреса в ответе: {atyp}")

    def _handshake_http_connect(self, sock: socket.socket, host: str, port: int, parsed_proxy: urllib.parse.ParseResult) -> None:
        auth_hdr = ""
        if parsed_proxy.username and parsed_proxy.password:
            user_pass = f"{urllib.parse.unquote(parsed_proxy.username)}:{urllib.parse.unquote(parsed_proxy.password)}"
            encoded = base64.b64encode(user_pass.encode("utf-8")).decode("utf-8")
            auth_hdr = f"Proxy-Authorization: Basic {encoded}\r\n"

        req = f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n{auth_hdr}\r\n"
        sock.sendall(req.encode("utf-8"))

        resp = b""
        while b"\r\n\r\n" not in resp:
            chunk = sock.recv(1024)
            if not chunk:
                break
            resp += chunk
            if len(resp) > 16384:  # защита от бесконечного потока от «прокси»
                raise ConnectionError("HTTP CONNECT прокси прислал слишком длинный ответ.")

        first_line = resp.split(b"\r\n")[0].decode("utf-8", errors="ignore")
        if "200" not in first_line:
            raise ConnectionError(f"HTTP CONNECT прокси вернул ошибку: {first_line}")


http_manager = HTTPClientManager()


@contextlib.asynccontextmanager
async def create_client(proxy_url: str = None, *args, **kwargs) -> AsyncGenerator[httpx.AsyncClient, None]:
    if proxy_url is None:
        proxy_value = None
        trust_env = True
    elif proxy_url == "":
        proxy_value = None
        trust_env = False
    else:
        normalized_proxy = _normalize_proxy_setting(proxy_url)
        if normalized_proxy == "":
            proxy_value = None
            trust_env = False
        else:
            proxy_value = normalized_proxy or None
            trust_env = normalized_proxy is not None

    if proxy_url is not None:
        limits = httpx.Limits(max_keepalive_connections=20, max_connections=50)
        timeout = kwargs.pop("timeout", None) or httpx.Timeout(25.0, connect=12.0, read=20.0, pool=15.0)
        async with httpx.AsyncClient(
            proxy=proxy_value,
            trust_env=trust_env,
            timeout=timeout,
            limits=limits,
            follow_redirects=True,
            **kwargs,
        ) as client:
            yield client
    elif kwargs:
        # Явно переданные параметры (например timeout=10.0) должны реально
        # применяться к запросу. Раньше они тихо отбрасывались через **kwargs
        # и запрос всегда уходил через общий shared-клиент с фиксированным
        # профилем таймаутов (25s/connect 12s/read 20s/pool 15s) — вызывающий
        # код думал, что задал свой таймаут, а на деле получал совсем другой.
        current_proxy = http_manager.get_proxy_settings()
        limits = httpx.Limits(max_keepalive_connections=20, max_connections=50)
        kwargs.setdefault("timeout", httpx.Timeout(25.0, connect=12.0, read=20.0, pool=15.0))
        async with httpx.AsyncClient(
            proxy=current_proxy or None,
            trust_env=current_proxy != "",
            limits=limits,
            follow_redirects=True,
            **kwargs,
        ) as client:
            yield client
    else:
        client = await http_manager.get_client()
        yield client


async def close_shared_client() -> None:
    await http_manager.close()


def get_proxy_settings(platform: str = None) -> str | None:
    return http_manager.get_proxy_settings(platform)


def connect_via_proxy_sync(target_host: str, target_port: int, proxy_url: str) -> socket.socket:
    return http_manager.connect_via_proxy_sync(target_host, target_port, proxy_url)


async def ws_connect_owned_sock(sock: socket.socket, *args, **kwargs):
    """websockets.connect поверх готового proxy-сокета; при ошибке (TLS, таймаут) сокет закрывается."""
    import websockets
    try:
        return await websockets.connect(*args, sock=sock, **kwargs)
    except BaseException:
        try:
            sock.close()
        except Exception:
            pass
        raise


async def open_proxied_connection(target_host: str, target_port: int, proxy_url: str, ssl_context=None):
    loop = asyncio.get_running_loop()
    sock = await loop.run_in_executor(None, connect_via_proxy_sync, target_host, target_port, proxy_url)
    try:
        return await asyncio.open_connection(
            sock=sock,
            ssl=ssl_context,
            server_hostname=target_host if ssl_context else None
        )
    except BaseException:
        # TLS-рукопожатие/отмена: иначе дескриптор сокета утекает
        try:
            sock.close()
        except Exception:
            pass
        raise
