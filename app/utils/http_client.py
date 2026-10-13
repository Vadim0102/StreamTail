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


class HTTPClientManager:
    """Централизованный менеджер асинхронных HTTP-клиентов и прокси-соединений."""

    def __init__(self) -> None:
        self._shared_client: httpx.AsyncClient | None = None
        self._last_proxy_url: str | None = None
        self._lock = asyncio.Lock()

    def get_proxy_settings(self, platform: str = None) -> str | None:
        config = db.get_setting("app_config") or {}
        if platform:
            if platform.lower() == "tts":
                tts_proxy = config.get("tts", {}).get("proxy_url", "").strip()
                if tts_proxy:
                    return tts_proxy
            plat_proxy = config.get("platforms", {}).get(platform.lower(), {}).get("proxy_url", "").strip()
            if plat_proxy:
                return plat_proxy
        proxy_url = config.get("app", {}).get("proxy_url", "").strip()
        return proxy_url if proxy_url else None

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
                    proxy=current_proxy,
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
        parsed = urllib.parse.urlparse(proxy_url)
        scheme = parsed.scheme.lower()
        proxy_host = parsed.hostname
        proxy_port = parsed.port or (1080 if "socks" in scheme else 8080)

        if not proxy_host:
            raise ValueError(f"Некорректный адрес прокси-сервера: {proxy_url}")

        sock = socket.create_connection((proxy_host, proxy_port), timeout=15.0)
        sock.setblocking(True)

        try:
            if "socks5" in scheme:
                self._handshake_socks5(sock, target_host, target_port)
            elif "http" in scheme:
                self._handshake_http_connect(sock, target_host, target_port, parsed)
            else:
                raise ValueError(f"Неподдерживаемый протокол прокси: {scheme}")
            return sock
        except Exception as e:
            sock.close()
            raise e

    def _handshake_socks5(self, sock: socket.socket, host: str, port: int) -> None:
        sock.sendall(b"\x05\x01\x00")
        res = sock.recv(2)
        if len(res) < 2 or res[0] != 5 or res[1] != 0:
            raise ConnectionError(f"Ошибка SOCKS5 рукопожатия: {res!r}")

        host_bytes = host.encode("utf-8")
        req = (
            struct.pack("!BBBB", 5, 1, 0, 3)
            + struct.pack("!B", len(host_bytes))
            + host_bytes
            + struct.pack("!H", port)
        )
        sock.sendall(req)

        reply = sock.recv(4)
        if len(reply) < 4 or reply[1] != 0:
            raise ConnectionError(f"SOCKS5 отклонил соединение: {reply[1] if len(reply) >= 2 else 'неизвестно'}")

        atyp = reply[3]
        if atyp == 1:
            sock.recv(6)
        elif atyp == 3:
            len_b = sock.recv(1)
            if len_b:
                sock.recv(len_b[0] + 2)
        elif atyp == 4:
            sock.recv(18)

    def _handshake_http_connect(self, sock: socket.socket, host: str, port: int, parsed_proxy: urllib.parse.ParseResult) -> None:
        auth_hdr = ""
        if parsed_proxy.username and parsed_proxy.password:
            user_pass = f"{parsed_proxy.username}:{parsed_proxy.password}"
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

        first_line = resp.split(b"\r\n")[0].decode("utf-8", errors="ignore")
        if "200" not in first_line:
            raise ConnectionError(f"HTTP CONNECT прокси вернул ошибку: {first_line}")


http_manager = HTTPClientManager()


@contextlib.asynccontextmanager
async def create_client(proxy_url: str = None, *args, **kwargs) -> AsyncGenerator[httpx.AsyncClient, None]:
    if proxy_url:
        limits = httpx.Limits(max_keepalive_connections=20, max_connections=50)
        timeout = kwargs.pop("timeout", None) or httpx.Timeout(25.0, connect=12.0, read=20.0, pool=15.0)
        async with httpx.AsyncClient(proxy=proxy_url, timeout=timeout, limits=limits, follow_redirects=True, **kwargs) as client:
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
        async with httpx.AsyncClient(proxy=current_proxy, limits=limits, follow_redirects=True, **kwargs) as client:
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


async def open_proxied_connection(target_host: str, target_port: int, proxy_url: str, ssl_context=None):
    loop = asyncio.get_running_loop()
    sock = await loop.run_in_executor(None, connect_via_proxy_sync, target_host, target_port, proxy_url)
    return await asyncio.open_connection(
        sock=sock,
        ssl=ssl_context,
        server_hostname=target_host if ssl_context else None
    )
