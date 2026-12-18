import json
import secrets
from fastapi import APIRouter, WebSocket, WebSocketDisconnect, status
from app.utils import db
from app.utils.logger import logger

router = APIRouter()


def _configured_overlay_token() -> str:
    config = db.get_setting("app_config") or {}
    return (config.get("app", {}) or {}).get("overlay_token", "").strip()


class ChatWebSocketManager:
    def __init__(self):
        self.active_connections: list[WebSocket] = []

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.append(websocket)

    def disconnect(self, websocket: WebSocket):
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)

    async def broadcast(self, message: str):
        for connection in list(self.active_connections):
            try:
                await connection.send_text(message)
            except Exception:
                self.disconnect(connection)


ws_manager = ChatWebSocketManager()


@router.websocket("/api/chat/ws")
async def chat_websocket_endpoint(websocket: WebSocket):
    from app.ui.web.server import get_core_app

    required_token = _configured_overlay_token()
    provided_token = websocket.query_params.get("token", "")
    if required_token and not secrets.compare_digest(provided_token.encode("utf-8"), required_token.encode("utf-8")):
        logger.warning("Web Chat WS: подключение отклонено — неверный overlay_token.")
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    await ws_manager.connect(websocket)
    try:
        while True:
            data = await websocket.receive_text()
            try:
                payload = json.loads(data)
                if not isinstance(payload, dict):
                    continue
                action = payload.get("action")
                platform = payload.get("platform")
                if platform is not None and not isinstance(platform, str):
                    continue
                core_app = get_core_app()

                if core_app:
                    # 1. Отправка ответа в чат через сокет
                    if action == "send" and platform:
                        text = payload.get("text", "")
                        reply_to = payload.get("reply_to")
                        if text:
                            await core_app.chat_service.send_message(
                                platform=platform.lower(),
                                text=text,
                                reply_parent_id=reply_to
                            )
                    # 2. Массовая отправка
                    elif action == "send_global":
                        text = payload.get("text", "")
                        if text:
                            await core_app.chat_service.send_global_message(text)
                    # 3. Модерация
                    elif action == "delete" and platform:
                        msg_id = payload.get("msg_id")
                        await core_app.chat_service.delete_message(platform, msg_id)
                    elif action == "timeout" and platform:
                        user_id = payload.get("user_id")
                        try:
                            duration = int(payload.get("duration", 600))
                        except (TypeError, ValueError):
                            duration = 600
                        duration = max(1, min(duration, 1209600))  # не больше 14 суток
                        await core_app.chat_service.ban_user(platform, user_id, duration=duration)
                    elif action == "ban" and platform:
                        user_id = payload.get("user_id")
                        await core_app.chat_service.ban_user(platform, user_id)
                    elif action == "shadow_user" and platform:
                        try:
                            shadowed = payload.get("shadowed")
                            if not isinstance(shadowed, bool):
                                raise ValueError("Не задано состояние теневого режима.")
                            user_id = payload.get("user_id", "")
                            username = payload.get("username", "")
                            core_app.chat_service.set_shadowed_user(
                                platform,
                                user_id,
                                username,
                                shadowed,
                            )
                            platform_type = platform.lower().split("__", 1)[0]
                            await ws_manager.broadcast(json.dumps({
                                "action": "shadow_user",
                                "platform": platform_type,
                                "user_id": str(user_id or "").strip(),
                                "username": str(username or "").strip(),
                                "shadowed": shadowed,
                            }, ensure_ascii=False))
                            await websocket.send_text(json.dumps({
                                "action": "shadow_user_result",
                                "success": True,
                                "shadowed": shadowed,
                            }, ensure_ascii=False))
                        except (TypeError, ValueError) as e:
                            await websocket.send_text(json.dumps({
                                "action": "shadow_user_result",
                                "success": False,
                                "error": str(e),
                            }, ensure_ascii=False))
                        except Exception as e:
                            logger.error(f"Web Chat WS: не удалось сохранить теневого пользователя: {e!r}")
                            await websocket.send_text(json.dumps({
                                "action": "shadow_user_result",
                                "success": False,
                                "error": "Не удалось сохранить настройку теневого пользователя.",
                            }, ensure_ascii=False))
            except Exception as e:
                logger.debug(f"Web Chat WS: ошибка обработки входящей команды: {e!r}")
    except WebSocketDisconnect:
        pass
    finally:
        ws_manager.disconnect(websocket)


async def broadcast_chat_message_to_web(data: dict):
    """Транслирует сообщение во все активные веб-оверлеи и боты."""
    await ws_manager.broadcast(json.dumps(data, ensure_ascii=False))
