from fastapi import APIRouter, Header, HTTPException, Query, status
from pydantic import BaseModel
from app.utils import db
from app.utils.logger import logger

router = APIRouter()


def _verify_api_token(
    token: str | None = Query(None),
    authorization: str | None = Header(None),
    x_api_token: str | None = Header(None),
):
    """Проверка overlay_token, если он задан в настройках приложения."""
    config = db.get_setting("app_config") or {}
    required_token = (config.get("app", {}) or {}).get("overlay_token", "").strip()
    if not required_token:
        return

    provided = None
    if token:
        provided = token
    elif x_api_token:
        provided = x_api_token
    elif authorization and authorization.lower().startswith("bearer "):
        provided = authorization[7:].strip()

    if provided != required_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Недействительный или отсутствующий API токен StreamTail."
        )


class StreamUpdate(BaseModel):
    platform: str | None = None
    title: str | None = None
    game: str | None = None


class ChatSendMessageRequest(BaseModel):
    platform: str
    text: str
    reply_to: str | None = None


class ChatSendGlobalRequest(BaseModel):
    text: str


class ChatModerateRequest(BaseModel):
    platform: str
    target_id: str
    reason: str = ""
    duration: int | None = None


@router.get("/api/status")
async def get_status():
    from app.ui.web.server import get_core_app
    core_app = get_core_app()
    status_data = {}
    if core_app:
        for name, plugin in core_app.plugin_manager.all().items():
            if plugin.enabled:
                status_data[name] = await plugin.get_status()
    return status_data


@router.get("/api/platforms")
async def get_platforms():
    """Возвращает список активных платформ."""
    from app.ui.web.server import get_core_app
    core_app = get_core_app()
    if not core_app:
        return {"platforms": []}

    platforms = []
    for name, plugin in core_app.plugin_manager.all().items():
        platforms.append({
            "name": name,
            "enabled": plugin.enabled,
            "channel": getattr(plugin, "channel_slug", "") or getattr(plugin, "owner_id", "") or ""
        })
    return {"platforms": platforms}


@router.post("/api/update")
async def update_stream(req: StreamUpdate):
    from app.ui.web.server import get_core_app
    core_app = get_core_app()
    results = {}
    if core_app:
        platforms = [req.platform] if req.platform else [n for n, p in core_app.plugin_manager.all().items() if p.enabled]
        for p in platforms:
            if req.title:
                results[f"{p}_title"] = await core_app.stream_service.update_title(p, req.title)
            if req.game:
                results[f"{p}_game"] = await core_app.stream_service.update_game(p, req.game)
    return results


# ── Эндпоинты для чат-ботов ──

@router.post("/api/chat/send")
async def send_chat_message(req: ChatSendMessageRequest, _=Query(None)):
    """Отправка сообщения на конкретную платформу (с поддержкой ответа в тред)."""
    from app.ui.web.server import get_core_app
    core_app = get_core_app()
    if not core_app:
        raise HTTPException(status_code=503, detail="StreamTail ядро недоступно")

    platform = req.platform.lower().strip()
    success = await core_app.chat_service.send_message(
        platform=platform,
        text=req.text,
        reply_parent_id=req.reply_to
    )
    return {"success": success, "platform": platform}


@router.post("/api/chat/send_global")
async def send_global_chat_message(req: ChatSendGlobalRequest):
    """Массовая отправка сообщения во все активные стрим-чаты."""
    from app.ui.web.server import get_core_app
    core_app = get_core_app()
    if not core_app:
        raise HTTPException(status_code=503, detail="StreamTail ядро недоступно")

    await core_app.chat_service.send_global_message(req.text)
    return {"success": True}


@router.post("/api/chat/delete")
async def delete_chat_message(req: ChatModerateRequest):
    from app.ui.web.server import get_core_app
    core_app = get_core_app()
    if not core_app:
        raise HTTPException(status_code=503, detail="StreamTail ядро недоступно")

    success = await core_app.chat_service.delete_message(req.platform.lower(), req.target_id)
    return {"success": success}


@router.post("/api/chat/timeout")
async def timeout_user(req: ChatModerateRequest):
    from app.ui.web.server import get_core_app
    core_app = get_core_app()
    if not core_app:
        raise HTTPException(status_code=503, detail="StreamTail ядро недоступно")

    duration = req.duration or 600
    success = await core_app.chat_service.ban_user(
        req.platform.lower(), req.target_id, reason=req.reason, duration=duration
    )
    return {"success": success, "duration": duration}


@router.post("/api/chat/ban")
async def ban_user(req: ChatModerateRequest):
    from app.ui.web.server import get_core_app
    core_app = get_core_app()
    if not core_app:
        raise HTTPException(status_code=503, detail="StreamTail ядро недоступно")

    success = await core_app.chat_service.ban_user(
        req.platform.lower(), req.target_id, reason=req.reason
    )
    return {"success": success}
