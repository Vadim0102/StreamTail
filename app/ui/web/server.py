import asyncio
from pathlib import Path
import time
import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from app.utils.logger import logger

# Допустимые источники запросов (заголовок Origin) и значения Host.
# Браузер ВСЕГДА присылает Origin при кросс-сайтовых POST и при WebSocket-рукопожатии, поэтому
# проверка Origin закрывает CSRF и Cross-Site WebSocket Hijacking со сторонних страниц,
# а проверка Host — DNS-rebinding. Клиенты без Origin (CLI, curl, OBS без Origin) не затрагиваются.
WEB_PORT = 8000
ALLOWED_ORIGINS = {
    f"http://127.0.0.1:{WEB_PORT}",
    f"http://localhost:{WEB_PORT}",
    "https://vadim0102.github.io",
}
ALLOWED_HOSTS = {
    f"127.0.0.1:{WEB_PORT}", f"localhost:{WEB_PORT}", "127.0.0.1", "localhost",
}
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


class LocalOriginGuard:
    """Pure-ASGI middleware: отсекает запросы с чужим Origin/Host (HTTP и WebSocket)."""

    def __init__(self, asgi_app):
        self.app = asgi_app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)

        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        host = headers.get("host", "").lower()
        origin = headers.get("origin")
        method = scope.get("method", "GET").upper() if scope["type"] == "http" else "WS"

        bad_host = bool(host) and host not in ALLOWED_HOSTS
        # GET/HEAD/OPTIONS со сторонним Origin пропускаем: ответ всё равно не прочитать без CORS,
        # а state-changing методы и WebSocket режем.
        bad_origin = origin is not None and origin.lower() not in ALLOWED_ORIGINS and method not in _SAFE_METHODS

        if bad_host or bad_origin:
            logger.warning(
                f"Web Server: запрос отклонён (host={host!r}, origin={origin!r}, method={method})."
            )
            if scope["type"] == "websocket":
                await receive()  # websocket.connect
                await send({"type": "websocket.close", "code": 1008})
            else:
                body = b'{"detail":"Forbidden origin"}'
                await send({
                    "type": "http.response.start", "status": 403,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())],
                })
                await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)


class StreamTailStaticFiles(StaticFiles):
    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if path.lower().endswith((".html", ".js", ".css")):
            response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
        return response


class SecurityHeadersMiddleware:
    """Базовые заголовки защиты для HTML и API без изменения логики приложения."""

    def __init__(self, asgi_app):
        self.app = asgi_app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = dict(message.get("headers", []))
                headers[b"x-content-type-options"] = b"nosniff"
                headers[b"referrer-policy"] = b"no-referrer"
                headers[b"permissions-policy"] = b"camera=(), microphone=(), geolocation=()"
                frameable = scope.get("path") in {"/", "/chat", "/dock"}
                if frameable:
                    headers.pop(b"x-frame-options", None)
                else:
                    headers[b"x-frame-options"] = b"DENY"
                content_type = headers.get(b"content-type", b"")
                if content_type.startswith(b"text/html"):
                    frame_ancestors = (
                        b"'self' https://vadim0102.github.io"
                        if frameable else b"'none'"
                    )
                    headers[b"content-security-policy"] = (
                        b"default-src 'self'; img-src 'self' https: data:; "
                        b"media-src 'self' https:; style-src 'self' 'unsafe-inline'; "
                        b"script-src 'self'; connect-src 'self' ws: wss:; "
                        b"frame-ancestors " + frame_ancestors + b"; base-uri 'self'; form-action 'self'"
                    )
                message["headers"] = list(headers.items())
            await send(message)

        await self.app(scope, receive, send_with_headers)


app = FastAPI(title="StreamTail API")
app.add_middleware(LocalOriginGuard)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[],
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["*"],
    allow_private_network=False,
)
app.add_middleware(SecurityHeadersMiddleware)

core_app_ref = None
server_instance = None
server_task = None


def get_core_app():
    global core_app_ref
    return core_app_ref


# Монтирование локальной директории статики для инкапсуляции веб-модуля
try:
    static_dir = Path(__file__).resolve().parent / "static"
    app.mount("/static", StreamTailStaticFiles(directory=str(static_dir)), name="static")
except Exception as e:
    logger.error(f"Web Server: ошибка монтирования статики: {e!r}")


@app.get("/", include_in_schema=False)
async def get_admin_panel():
    index_path = static_dir / "index.html"
    css_version = (static_dir / "app.css").stat().st_mtime_ns
    js_version = (static_dir / "app.js").stat().st_mtime_ns
    asset_version = f"{css_version:x}-{js_version:x}"
    content = index_path.read_text(encoding="utf-8")
    content = content.replace("/static/app.css", f"/static/app.css?v={asset_version}")
    content = content.replace("/static/app.js", f"/static/app.js?v={asset_version}")
    return HTMLResponse(
        content=content,
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
        },
    )


from app.ui.web.routes import router as routes_router, public_router
from app.ui.web.websocket import router as ws_router
from app.ui.web.overlay import router as overlay_router

app.include_router(routes_router)
app.include_router(public_router)
app.include_router(ws_router)
app.include_router(overlay_router)


def start_web_server(app_core):
    global core_app_ref, server_instance, server_task
    core_app_ref = app_core
    config = uvicorn.Config(app, host="127.0.0.1", port=WEB_PORT, loop="asyncio", log_level="warning")
    server_instance = uvicorn.Server(config)
    server_task = asyncio.create_task(server_instance.serve())


async def wait_for_web_server_start(timeout: float = 30.0) -> None:
    if not server_instance or not server_task:
        raise RuntimeError("Веб-сервер не создал задачу запуска.")

    deadline = time.monotonic() + timeout
    while not server_instance.started:
        if server_task.done():
            await server_task
            raise RuntimeError("Веб-сервер завершился до завершения запуска.")
        if time.monotonic() >= deadline:
            raise TimeoutError("Веб-сервер не запустился за отведенное время.")
        await asyncio.sleep(0.05)

    logger.info("FastAPI Web-сервер запущен на http://127.0.0.1:8000")


async def stop_web_server():
    global server_instance, server_task
    if server_instance:
        logger.info("Останавливаем FastAPI Web-сервер...")
        server_instance.should_exit = True

        # Раньше здесь дополнительно вызывался `await server_instance.shutdown()`
        # ПОВЕРХ уже запущенной задачи serve() (которая при should_exit=True сама
        # запускает свой внутренний shutdown()). Два параллельных shutdown()
        # одновременно пытались корректно закрыть одни и те же живые websocket-
        # соединения (оверлей), из-за чего библиотека websockets иногда бросала
        # InvalidState("connection is closing") — и это исключение никто не
        # забирал (задача serve() создавалась через create_task без сохранения
        # ссылки), поэтому asyncio печатал его как необработанное. Теперь
        # shutdown выполняется только штатным путём внутри serve(), а мы просто
        # дожидаемся завершения этой же задачи и гасим уже известную безобидную
        # гонку, если она всё же случится.
        if server_task:
            try:
                await asyncio.wait_for(server_task, timeout=5.0)
            except asyncio.TimeoutError:
                logger.debug("Web Server: превышено время штатной остановки, отменяем задачу сервера.")
                server_task.cancel()
            except Exception as e:
                logger.debug(f"Web Server: не критичное исключение при остановке сервера: {e!r}")

        server_instance = None
        server_task = None
