import asyncio
from pathlib import Path
import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from app.utils.logger import logger

app = FastAPI(title="StreamTail API")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["https://pub.cmdev.pw"],
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["*"],
    allow_private_network=True,
)

core_app_ref = None
server_instance = None
server_task = None


def get_core_app():
    global core_app_ref
    return core_app_ref


# Монтирование локальной директории статики для инкапсуляции веб-модуля
try:
    static_dir = Path(__file__).resolve().parent / "static"
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")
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
    config = uvicorn.Config(app, host="127.0.0.1", port=8000, loop="asyncio", log_level="warning")
    server_instance = uvicorn.Server(config)
    server_task = asyncio.create_task(server_instance.serve())
    logger.info("🌐 FastAPI Web-сервер запущен на http://127.0.0.1:8000")


async def stop_web_server():
    global server_instance, server_task
    if server_instance:
        logger.info("🌐 Останавливаем FastAPI Web-сервер...")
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
