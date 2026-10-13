from pathlib import Path
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, FileResponse, RedirectResponse
from app.utils.logger import logger

router = APIRouter()
static_dir = Path(__file__).resolve().parent / "static"


@router.get("/chat")
async def get_chat_overlay(request: Request):
    """Перенаправляет на /static/overlay.html с сохранением всех переданных query-параметров."""
    try:
        query_str = str(request.query_params)
        url = f"/static/overlay.html?{query_str}" if query_str else "/static/overlay.html"
        return RedirectResponse(url=url)
    except Exception as e:
        logger.error(f"Web Overlay: ошибка перенаправления: {e!r}")
        return HTMLResponse(content="<h3>Ошибка загрузки оверлея</h3>")


@router.get("/dock")
async def get_obs_dock():
    """Компактная панель управления для OBS Browser Dock."""
    return FileResponse(static_dir / "dock.html")


@router.get("/dock.css")
async def get_dock_css():
    return FileResponse(static_dir / "dock.css", media_type="text/css")


@router.get("/dock.js")
async def get_dock_js():
    return FileResponse(static_dir / "dock.js", media_type="application/javascript")


@router.get("/overlay.css")
async def get_overlay_css():
    css_path = static_dir / "overlay.css"
    if css_path.exists():
        return FileResponse(css_path, media_type="text/css")
    return HTMLResponse(content="", status_code=404)


@router.get("/overlay.js")
async def get_overlay_js():
    js_path = static_dir / "overlay.js"
    if js_path.exists():
        return FileResponse(js_path, media_type="application/javascript")
    return HTMLResponse(content="", status_code=404)
