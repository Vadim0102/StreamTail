# StreamTail REST API

Локальный REST API веб-режима StreamTail доступен по адресу `http://127.0.0.1:8000`.
Интерактивная OpenAPI-документация: `/docs`; схема: `/openapi.json`.
Пути платформ принимают `instance_id` из конфигурации (`twitch`, `youtube__2`,
`custom__my-api`), а не только тип платформы.

## Авторизация

При включённой защите полный доступ к API требует `app.admin_token`.
`app.overlay_token` разрешает только GET/HEAD-запросы и предназначен для
чтения публичных данных. Передавайте ключ одним из способов:

```http
Authorization: Bearer <admin_token>
```

```http
X-API-Token: <admin_token>
```

или `?token=<token>` для совместимости. Не публикуйте административные ключи.

## Основные маршруты

| Метод и путь | Назначение |
|---|---|
| `GET /api/access` | Публично сообщает `{ "enabled": boolean }`. |
| `GET /api/access/keys` | Вернуть ключ оверлея; только для администратора. |
| `POST /api/access/overlay/rotate` | Перевыпустить только ключ оверлея, не меняя admin-токен; только для администратора. |
| `POST /api/access/enable`, `/rotate`, `/disable` | Включить защиту, заменить оба ключа или отключить защиту; требуют admin-токен. |
| `GET /api/status` | Статусы включённых платформ, объект `instance_id → status`. |
| `GET /api/platforms` | Список подключений, включая `name`, `label`, `enabled`, `channel`, `broadcast_id` и `preview_url`. |
| `POST /api/platforms/{platform}/enabled` | JSON `{ "enabled": true }`; переключить подключение. |
| `GET /api/config` | Конфигурация, профили, тема и UI-настройки. Секреты возвращаются как `********`, прокси-маскируются. |
| `PUT /api/config` | JSON `{ "config": {...}, "ui_preferences": {...} }`; сохранить настройки и переподключить изменившиеся чаты. Credentials находятся в `config.credentials` и ссылаются из платформ через `credential_id` / `chat_credential_id`. |
| `POST /api/profiles`, `/api/profiles/clone`, `/api/profiles/switch` | JSON `{ "name": "..." }`; создать, клонировать или активировать профиль. Для клонирования передайте `source_name`. |
| `PATCH /api/profiles` | JSON `{ "name": "...", "new_name": "..." }`; переименовать профиль. |
| `DELETE /api/profiles/{name}` | Удалить профиль (Default удалить нельзя). |
| `GET /api/auth/status` | Состояние OAuth-авторизации по типам платформ. |
| `POST /api/auth` | JSON `{ "platform": "youtube" }`; запустить OAuth для `twitch`, `youtube`, `livevk`, `kick`, `goodgame` или `donationalerts`. |

Запись `config.credentials` может содержать `id`, `name`, `platform`, `secret`
(API-токен/cookies), `client_id` и `client_secret`. Веб-ответ маскирует
`secret` и `client_secret`; пустые поля при сохранении сохраняют прежние
секреты. Выбранный платформой `credential_id` используется для API и OAuth,
а `chat_credential_id` — для отдельного набора данных чата. Если OAuth-поля
не заданы в записи, используются Client ID/Secret из старых настроек платформы.

### Трансляции и чат

| Метод и путь | Назначение |
|---|---|
| `POST /api/update` | JSON `{ "platform": "twitch", "title": "...", "game": "..." }`; менять название/категорию одного или всех включённых подключений. |
| `GET /api/platforms/{platform}/broadcasts?channel_name=@handle` | Список доступных трансляций. YouTube: `channel_name` принимает `@handle`, URL, ID канала или название и возвращает публичные видео указанного канала; без параметра используется настройка подключения или список OAuth-аккаунта. |
| `GET /api/platforms/{platform}/live-streams` | Доступные потоки для привязки (YouTube). |
| `POST /api/platforms/{platform}/streams` | Создать трансляцию YouTube или RUTUBE. Поля: `title`, `game`, `description`; дополнительные параметры платформы см. в OpenAPI. |
| `PUT /api/platforms/{platform}/streams/{broadcast_id}` | Изменить поддерживаемые параметры трансляции. |
| `POST /api/platforms/{platform}/streams/{broadcast_id}/select` | Выбрать трансляцию для подключения. |
| `POST /api/platforms/{platform}/streams/{action}` | Действия платформы: `publish` или `stop`, если поддерживаются. |
| `POST /api/platforms/{platform}/thumbnail?filename=...&broadcast_id=...` | Загрузить изображение обложки; тело запроса — байты изображения, `Content-Type: image/*`. |
| `POST /api/chat/send` | JSON `{ "platform": "twitch", "text": "...", "reply_to": "..." }`. |
| `POST /api/chat/send_global` | JSON `{ "text": "..." }`; отправить во все доступные чаты. |
| `POST /api/chat/delete` | JSON `{ "platform": "...", "target_id": "..." }`. |
| `POST /api/chat/timeout` | JSON `{ "platform": "...", "target_id": "...", "reason": "", "duration": 600 }`. |
| `POST /api/chat/ban` | JSON `{ "platform": "...", "target_id": "...", "reason": "" }`. |

### Вспомогательные маршруты

| Метод и путь | Назначение |
|---|---|
| `GET /api/users`; `POST /api/users`; `PATCH/DELETE /api/users/{user_id}` | Локальный справочник пользователей и ролей. |
| `POST /api/users/{user_id}/identities`; `DELETE /api/users/{user_id}/identities/{identity_id}` | Связать или отвязать платформенный аккаунт. |
| `GET /api/announcements?title=...&game=...` | Сформировать текст анонса. |
| `POST /api/announcements/telegram`, `/discord` | JSON `{ "text": "..." }`; отправить анонс. |
| `POST /api/tts/clear`, `/api/tts/test` | Очистить очередь озвучки или проверить TTS. |
| `GET /api/tts/devices`, `GET /api/tts/voices` | Устройства вывода и доступные голоса. |
| `GET /api/games/search?query=...` | Поиск игр/категорий Twitch. |
| `POST /api/games/favorites` | JSON `{ "game": "..." }`; добавить избранную категорию. |
| `GET /api/logs?lines=200` | Последние строки лога (максимум 1000). |

Ошибки возвращаются как JSON с полем `detail` и соответствующим HTTP-кодом.
