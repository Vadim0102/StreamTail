from pathlib import Path
from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, HTMLResponse

router = APIRouter()
static_dir = Path(__file__).resolve().parent / "static"


def _page_response(filename: str, assets: dict[str, str]) -> HTMLResponse:
    content = (static_dir / filename).read_text(encoding="utf-8")
    for asset, route in assets.items():
        version = (static_dir / asset).stat().st_mtime_ns
        content = content.replace(f"./{asset}", f"{route}?v={version:x}")
    return HTMLResponse(
        content=content,
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
        },
    )


@router.get("/chat")
async def get_chat_overlay(request: Request):
    """Отдаёт оверлей с версионированными JS/CSS, обходя устаревший browser cache."""
    return _page_response("overlay.html", {
        "overlay.css": "/overlay.css",
        "overlay.js": "/overlay.js",
    })


@router.get("/dock")
async def get_obs_dock():
    """Компактная панель управления для OBS Browser Dock."""
    return _page_response("dock.html", {
        "dock.css": "/dock.css",
        "dock.js": "/dock.js",
    })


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
