# StreamTail WebSocket API

Единая точка чата для панели, OBS overlay, OBS Dock и внешних клиентов:

```text
ws://127.0.0.1:8000/api/chat/ws
wss://<host>/api/chat/ws
```

При включённой защите подключайтесь без ключа в URL, затем первым сообщением
отправьте JSON `{"action":"auth","token":"<overlay_token>"}`. Браузерные клиенты
могут получить ключ из URL-фрагмента `#token=...`; фрагмент не отправляется
HTTP-серверу. Устаревший `?token=...` пока поддерживается для совместимости.
Без корректной авторизации сервер закроет соединение с кодом `1008`.
Администраторский ключ разрешает команды управления; ключ оверлея — только
чтение. Авторизация на платформах выполняется сервером и в WebSocket-клиент
не передаётся.

Каждое сообщение — UTF-8 JSON. Клиенты должны принимать как chat-события, так и
объекты с `action`; неизвестные действия игнорируются. Чат-сообщения истории
имеют `is_history: true` и не должны отображаться как новые сообщения или
озвучиваться.

## StreamTail → клиент

Новое сообщение передаётся объектом:

```json
{
  "id": "message-id",
  "platform": "livevk__2",
  "author": {
    "id": "user-id",
    "name": "Имя",
    "avatar_url": null,
    "is_mod": true,
    "is_owner": false,
    "is_sub": false,
    "badges": ["moderator"]
  },
  "text": "Текст <img src=\"https://...\" class=\"chat-emote\" alt=\":smile:\">",
  "timestamp": 1794089898509,
  "is_history": false
}
```

В `text` допустим безопасный `<img class="chat-emote">` для смайлов.
Дополнительные поля могут включать `channel`, `channel_label`,
`hide_from_overlay`, `tenor_media`, `platform_color` и `platform_name`.

Служебные сообщения:

| JSON | Смысл |
|---|---|
| `{"action":"update_id","platform":"...","old_id":"...","new_id":"..."}` | Связать локальное эхо отправленного сообщения с реальным ID платформы. |
| `{"action":"delete","platform":"...","msg_id":"..."}` | Сообщение удалено модерацией. |
| `{"action":"ban_user","platform":"...","username":"..."}` | Пользователь заблокирован; клиенты могут пометить его сообщения. |
| `{"action":"reaction_update","platform":"youtube","reactions":[{"emoji":"🎉","count":7}]}` | Текущие агрегированные YouTube-реакции; пустой `reactions` очищает индикатор платформы. |

## Клиент → StreamTail

| Действие | Поля |
|---|---|
| `send` | `platform`, `text`, необязательно `reply_to`; отправить в один чат. |
| `send_global` | `text`; отправить во все доступные чаты. |
| `delete` | `platform`, `msg_id`; удалить сообщение. |
| `timeout` | `platform`, `user_id`, необязательно `duration` в секундах (по умолчанию 600, ограничение 1–1 209 600). |
| `ban` | `platform`, `user_id`; постоянная блокировка, если платформа поддерживает её. |

Пример:

```json
{"action":"send","platform":"twitch","text":"Привет!","reply_to":"parent-id"}
```

Команды выполняются для точного `instance_id`. Поддержка отправки и
модерации зависит от платформы; WebSocket не возвращает отдельный ACK на
каждую команду. Для диагностируемого результата используйте REST-маршруты
`/api/chat/*` из [REST API](streamtail.md).
