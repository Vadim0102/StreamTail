# StreamTail — руководство для ИИ-агентов

> Версия документа относится к StreamTail **4.0.1** (`app/core/__init__.py → __version__`).
> Документ составлен по чтению исходников; всё, что здесь названо «фактом», подтверждено кодом.
> Места, где вывод сделан из чтения без запуска, помечены **(не проверено запуском)**.
> Рекомендуемое имя в репозитории: `AGENTS.md` (или `CLAUDE.md`) в корне либо `docs/AI_GUIDE.md`.

---

## 0. Прочитай это первым

### 0.1. Одним абзацем

StreamTail — локальное приложение на Python (asyncio), которое подключается к чатам и API шести стрим-платформ (Twitch, YouTube, VK Видео Live, Kick, GoodGame, RUTUBE) плюс «своим» платформам через настраиваемый HTTP/WebSocket-плагин. Оно собирает статусы эфиров в один дашборд, объединяет чаты в мультичат, умеет менять название/категорию, управлять эфирами (YouTube/RUTUBE), озвучивать чат (TTS), рассылать анонсы (Telegram/Discord) и отдавать OBS-оверлей и OBS-Dock. Интерфейсов два: **веб-панель** (FastAPI + статический HTML/JS/CSS без сборки, режим по умолчанию) и **desktop** (Tkinter, флаг `--desktop`). Ядро (`app/core`, `app/services`, `app/platforms`) общее.

### 0.2. Золотые правила (нарушение ломает проект)

1. **Файлы в репозитории в CRLF.** 88 из 95 `.py` (остальные — пустые `__init__.py`), все `.js/.css/.html/.md/.yml/.txt` — с `\r\n`. Правя файл, сохраняй CRLF. Если твой инструмент правки требует точного совпадения строк — учитывай `\r`. После правки проверь: `file path` должен показывать «with CRLF line terminators». Не конвертируй файлы целиком в LF — это даст гигантский diff. (Исключение: `installer_full.iss` — LF.)
2. **Тестов нет.** Нет `tests/`, нет линтера в CI. Проверка — вручную:
   ```bash
   python -m compileall -q app main.py            # синтаксис Python
   node --check app/ui/web/static/app.js          # синтаксис JS (то же для dock.js, overlay.js)
   python main.py                                  # старт; затем http://127.0.0.1:8000 и /docs
   ```
3. **Ключ платформы — это `instance_id`, а не тип.** Ключи вида `twitch`, `youtube__2`, `custom__my-api` встречаются в конфиге, в `plugin_manager`, в `platform` у каждого события и сообщения, в REST-путях. Тип = `instance_id.split("__", 1)[0]`. Никогда не подставляй тип там, где нужен экземпляр (см. §4.3).
4. **Секреты не попадают в логи и в ответы API.** Для логов — `app.utils.log_redact` (`redact`, `redact_dict`, `redact_proxy_url`); для `/api/config` — маскирование `********` (§10.3). `loguru` настроен с `diagnose=False` намеренно.
5. **Любой текст из чата — недоверенный.** В веб-клиентах он экранируется; в HTML допускается только `<img>` смайла с белого списка CDN (§13). Не добавляй `innerHTML` с данными чата без `escapeHtml`.
6. **Контракты общие для многих потребителей.** `ChatMessage.to_dict()`, словарь статуса, действия WebSocket, структура конфига читаются Python-ядром, веб-UI, оверлеем, dock, публичными страницами и десктопом. Меняя форму — найди всех потребителей (`grep`), см. §5 и §14.
7. **Язык проекта — русский.** UI-тексты, комментарии, сообщения логов и коммит-тексты — на русском; идентификаторы — английские. Сохраняй стиль и тон существующих строк.
8. **Сеть — только через `app.utils.http_client`** (`create_client`, `get_proxy_settings`, `connect_via_proxy_sync`/`open_proxied_connection` для сокетов). Прокси настраивается на трёх уровнях (§6.4); прямой `httpx.AsyncClient()` обходит эту логику.
9. **Не блокируй event loop.** Всё ядро — один asyncio-loop. Синхронные операции (диск, `sounddevice`, `pytchat`) уходят в `run_in_executor`/`asyncio.to_thread`/отдельный поток (примеры: `ChatService._raw_log_executor`, `TTSService._read_and_play_audio_sync`, YouTube `_chat_thread_loop`).
10. **Не добавляй зависимости без нужды.** `requirements.txt` уже содержит лишнее (`PyYAML`, `pygame-ce` не импортируются нигде — **факт**, проверено поиском по исходникам). Предпочитай stdlib/`httpx`.

### 0.3. Что НЕ является частью проекта

- Папки `__pycache__` (в присланном ZIP — `cpython-314`; это артефакты запуска автора, игнорируй; есть `.gitignore`).
- `native_window.cpython-314.pyc` в `app/ui/web/__pycache__` — след удалённого модуля `native_window`; исходника нет.
- `app/plugins/system/log.py` (`SystemLoggerPlugin`) — **не загружается** `PluginManager` (он сканирует только `app/platforms`). Мёртвый код-пример.
- `app/ui/cli/` — минимальный Typer-клиент поверх REST (`update`, `status`); `__init__.py` содержит `TODO (Фаза 3)`. В `main.py` не подключён.

---

## 1. Быстрый старт разработки

| Что | Значение |
|---|---|
| Python | README: 3.10+; CI: 3.11; автор запускает 3.14 (по `.pyc`). В коде используются аннотации вида `X \| None` (нужен 3.10+). |
| Установка | `python -m venv .venv` → активировать → `pip install -r requirements.txt` |
| Запуск web | `python main.py` → панель `http://127.0.0.1:8000`, Swagger `http://127.0.0.1:8000/docs` |
| Запуск desktop | `python main.py --desktop` (или `-d`). **Веб-сервер в этом режиме НЕ стартует** (`start_background(start_web=False)`), поэтому `/chat` (оверлей), `/dock` и REST недоступны. |
| Порты | Веб: `127.0.0.1:8000` (константа `WEB_PORT` в `app/ui/web/server.py`; значение продублировано в `app/ui/cli/main.py`, `public-boot.js`, `core/app.py` (лог)). OAuth-колбэк: `localhost:19234/callback` (`BaseOAuthHandler.PORT`). |
| Данные приложения | `get_app_data_dir()`: Windows `%APPDATA%/StreamTail`, macOS `~/Library/Application Support/StreamTail`, Linux `$XDG_CONFIG_HOME` или `~/.config/StreamTail` |
| Что внутри | `streamtail.db` (SQLite, WAL), `.device_id` (запасной идентификатор, если у ОС нет HWID), `logs/` |
| Логи | `logs/streamtail_<run>.log` (DEBUG, ротация 5 МБ, хранение 10 дней), `logs/chat_parsed_<run>.ndjson` (удаляются старше 7 дней), `logs/raw/raw_<платформа>_<run>.ndjson`, архив старых логов `logs/archive/logs_archive_*.zip` (хранятся 10 дней). Веб-вкладка «Лог событий» читает последний `streamtail_*.log` через `/api/logs`. |
| Windows event-loop | Для Python < 3.12 на Windows ставится `WindowsSelectorEventLoopPolicy` (`main.py → _configure_event_loop_policy`). |
| Сборка | Nuitka через GitHub Actions (§16) |

Полезно при отладке: чтобы начать с чистого состояния, закрой приложение и удали `streamtail.db` из каталога данных (токены и настройки пропадут).

---

## 2. Карта репозитория

```
main.py                         # точка входа: argparse (--desktop), web/desktop-запуск, защита от ошибок Tk
requirements.txt
installer_full.iss              # Inno Setup (Windows-установщик), версия продублирована
README.md                       # пользовательская документация (RU), бейдж версии с маркером <!-- VERSION -->
assets/                         # иконки, скриншоты, instructions.txt (инструкция по регистрации приложений на платформах)
docs/api/<платформа>.md         # карты эндпоинтов платформ (twitch, youtube, kick, livevk, goodgame, rutube)
.github/workflows/build_nuitka.yml

app/
  core/                         # ЯДРО
    app.py                      #   StreamTailApp — оркестратор (сервисы, плагины, шина, web, обновление конфига)
    event_bus.py                #   EventBus + EventType (pub/sub, sync и async обработчики)
    plugin_manager.py           #   PluginManager — создаёт экземпляры плагинов из config["platforms"]
    scheduler.py                #   Scheduler — периодический опрос get_status() с backoff
    schemas.py                  #   ChatAuthor, ChatMessage (dataclass)
    service_container.py        #   container — глобальный реестр сервисов (get/register)
    __init__.py                 #   __version__ (источник версии)
  plugins/base.py               # BasePlugin — абстрактный контракт платформы
  platforms/<тип>/              # ПЛАГИНЫ ПЛАТФОРМ: plugin.py (+ chat.py, client.py, eventsub.py, api_quota.py)
    twitch/ youtube/ kick/ livevk/ goodgame/ rutube/ custom/
  auth/                         # OAuth2: base_oauth.py, oauth_server.py, token_store.py, по файлу на платформу
  services/                     # chat_service, stream_service, game_service, notification_service,
                                #   tts_service, announcement_service, tenor_service
  utils/                        # config, db, crypto, paths, logger, log_redact, raw_log, http_client, reconnect,
                                #   profile_manager, theme_manager, text_utils, emotes, token_parser,
                                #   hotkeys, capture_protection, icon_manager
  ui/
    web/                        # FastAPI: server.py, routes.py, websocket.py, overlay.py, api.py
      static/                   #   index.html + app.js + app.css (панель), overlay.*, dock.*, public/*
    desktop/                    # Tkinter: main_window/*, settings_tab.py (≈2000 строк), auth_tab.py, settings/
    cli/                        # Typer-клиент поверх REST (минимальный)
```

Крупнейшие файлы (где чаще всего придётся работать): `ui/desktop/settings_tab.py` (~2000 строк), `ui/desktop/main_window/chat_panel.py` (~1140), `ui/web/static/app.js` (~990 строк, но с очень длинными строками), `platforms/youtube/client.py` (~900), `ui/web/routes.py` (~800), `platforms/rutube/plugin.py` (~670).

---

## 3. Общая картина

```
                         ┌──────────────────────── StreamTailApp (core/app.py) ────────────────────────┐
 Платформы (интернет)    │                                                                              │
  Twitch IRC/Helix  ◄──► │  PluginManager ──► плагины: TwitchPlugin, YouTubePlugin, KickPlugin, ...     │
  YouTube API/pytchat    │        │  (instance_id → BasePlugin)        │ chat_client / api_client       │
  Kick Pusher/REST       │        │                                    ▼                                │
  VK pubsub/REST         │   Scheduler ──get_status()──┐        EventBus  (pub/sub, in-process)          │
  GoodGame WS/REST       │                             ▼          ▲  ▲  ▲                               │
  RUTUBE REST (poll)     │            stream.status_checked ──────┘  │  │ chat.message_received ...     │
  custom: HTTP/WS        │                                           │  │                               │
                         │  ChatService ◄── подписка ────────────────┘  │                               │
                         │  TTSService  ◄── подписка ───────────────────┤                               │
                         │  NotificationService ◄── подписка ───────────┤                               │
                         │  StreamTailApp._setup_event_subscriptions ───┘ → broadcast в WebSocket       │
                         └───────────────┬──────────────────────────────────────────────┬───────────────┘
                                         │ REST /api/*, WS /api/chat/ws                 │ прямые вызовы
                              ┌──────────▼───────────┐                        ┌─────────▼─────────┐
                              │ Веб: FastAPI+статика │                        │ Desktop: Tkinter  │
                              │ панель / оверлей /   │                        │ (подписан на шину │
                              │ dock / public-boot   │                        │  и зовёт ядро)    │
                              └──────────────────────┘                        └───────────────────┘
```

Принципы:

- **Один процесс, один asyncio-loop.** Web-режим: `asyncio.run(_run_web())`. Desktop-режим: свой `new_event_loop()` + `async_tkinter_loop.async_mainloop`.
- **Шина событий — главный клей.** Плагины ничего не знают об UI: они публикуют `chat.*`/`stream.*` события, а `ChatService`, `TTSService`, `NotificationService`, десктоп-GUI и WebSocket-вещатель подписаны.
- **Плагины получают шину через `container.get("event_bus")`** (глобальный `ServiceContainer`), а не через аргументы конструктора. Это сделано повсеместно; в новом плагине делай так же.
- **Состояние конфигурации — один живой dict** `StreamTailApp.config`. Его же держат `GameService`, `ChatService`; `TTSService` получает `config["tts"]` и обновляется в `update_app_config`.

### 3.1. Старт приложения

`main.py` → `StreamTailApp.__init__` (создаёт всё, но ничего не запускает):

1. `load_config()` → читает из SQLite активный профиль (см. §6).
2. `EventBus()`, `PluginManager(config)`.
3. Сервисы: `StreamService`, `GameService`, `NotificationService` (сразу подписывается на `stream.status_checked`), `TTSService` (подписывается на `chat.message_received`), `ChatService` (подписывается на `chat.message_received`).
4. `container.register(...)`: `event_bus`, `stream`, `games`, `config`, `tts`, `chat`. (`NotificationService` и `Scheduler` в контейнер **не** регистрируются.)
5. `Scheduler(event_bus, plugin_manager)`.

`await app.start_background(start_web=True|False)`:

1. (если web) `start_web_server(self)` → задача uvicorn на `127.0.0.1:8000`; `wait_for_web_server_start()`; в лог печатается рамка со ссылками.
2. `plugin_manager.load_plugins()` — создаёт экземпляры плагинов по `config["platforms"]`.
3. `tts_service.start()` — запускает воркер очереди (если доступны движки).
4. `_setup_event_subscriptions()` — подписки ядра на шину (кэш статусов, трансляция в WebSocket).
5. Для каждого `enabled` плагина с `start_chat_listener` — `_spawn(plugin.start_chat_listener())`.
6. `emit(PLUGINS_LOADED, {"plugins": [...]})`.
7. `scheduler.start(interval=config["app"]["check_interval"] or 15)`.

Desktop: `StreamTailGUI(app)` создаётся **до** `start_background`; `app.gui = gui`; фон запускается задачей в том же loop.

Остановка: `shutdown_async()` — `scheduler.stop()`, `tts.stop()`, `stop_web_server()`, `stop_chat_listener()` у всех плагинов (`gather`), `close_shared_client()`. Идемпотентна (`_is_shutdown`). `_spawn()` хранит сильные ссылки на фоновые задачи (иначе GC может убить задачу) — **используй `_spawn`, а не голый `create_task`, для долгоживущих задач в `StreamTailApp`**.

### 3.2. EventBus (`app/core/event_bus.py`)

- `subscribe(pattern, callback)`, `unsubscribe`, `emit(name, data)`. Поддерживается шаблон с `*` на конце (`"chat.*"`).
- `emit` **синхронный**: обычные обработчики вызываются сразу в потоке вызывающего; `async def` обработчики планируются `loop.create_task` (нужен запущенный loop, иначе предупреждение).
- Исключения обработчиков **логируются и не пробрасываются** — один сломанный подписчик не ломает остальных.
- **Вызывать `emit` из чужого потока небезопасно** для async-обработчиков (нужен запущенный loop). YouTube-чат работает в отдельном потоке (pytchat) и передаёт сообщение в основной loop через `self._main_loop.call_soon_threadsafe(self._emit_message, msg)` — делай так же, если нужно эмитить из потока.
- Типы (`EventType`) и полезная нагрузка:

| Событие | Полезная нагрузка | Кто публикует | Кто подписан |
|---|---|---|---|
| `chat.message_received` | `ChatMessage.to_dict()` (см. §5.1) | чат-клиенты платформ, `ChatService._echo_locally` | `ChatService`, `TTSService`, `StreamTailApp` (→ WS), десктоп `ChatView` |
| `chat.message_deleted` | `{platform, msg_id}` | Twitch (CLEARMSG), `YouTubePlugin.delete_chat_message` | `StreamTailApp` (→ WS `delete`), десктоп |
| `chat.message_id_updated` | `{platform, old_id, new_id}` | `register_sent_echo` у плагинов, Twitch при узнавании эха | `StreamTailApp` (→ WS `update_id`), десктоп |
| `chat.user_banned` | `{platform, username}` | Twitch (CLEARCHAT) | `StreamTailApp` (→ WS `ban_user`), десктоп |
| `chat.history_loaded` | `{platform}` | чат-клиенты после подгрузки истории | (подписчиков в коде нет) |
| `stream.status_checked` | словарь статуса (§5.2) | `Scheduler`, Twitch EventSub, десктоп-диалоги после действий | `NotificationService`, `StreamTailApp._cache_platform_status`, десктоп |
| `plugins.loaded` | `{"plugins": [...]}` (десктоп эмитит `{}`) | `start_background`, десктоп-настройки | десктоп (перестроить карточки/чат-цели) |

### 3.3. PluginManager и экземпляры платформ

- Источник правды — `config["platforms"]`: словарь `instance_id → настройки`.
- `instance_id` = ключ в этом словаре. Тип платформы = часть до первого `"__"`, приведённая к нижнему регистру: `twitch`, `twitch__2`, `custom__my-api` → пакеты `app.platforms.twitch`, `app.platforms.custom`.
- Для каждого ключа менеджер импортирует `app.platforms.<тип>.plugin`, находит **все** подклассы `BasePlugin` в модуле (кроме самого `BasePlugin`) и создаёт экземпляр: `cls(config=platform_cfg)`, затем `instance.instance_id = instance_id`, `enable()` если `enabled != False`.
  - **Ловушка:** если в `plugin.py` импортировать ещё один класс-наследник `BasePlugin`, он тоже будет инстанцирован и перезапишет первый. Держи в `plugin.py` ровно один плагин.
- Уже созданный экземпляр при повторном `load_plugins()` не пересоздаётся, ему обновляется `config`.
- `get(name)`: сначала точное совпадение `instance_id` (без учёта регистра); если имя без `"__"` — запасной поиск по типу (вернёт первый экземпляр типа). Имя с `"__"`, не найденное точно, → `None`.
- `all()` возвращает **живой** dict `instance_id → plugin` (в `update_app_config` из него делается `pop`).
- Правило нейминга новых экземпляров (веб-UI, `app.js`): первый экземпляр типа — `twitch`; следующие — `twitch__2`, `twitch__3`; custom — `custom__<slug>` (slug из названия: NFKD → ascii → `[^a-z0-9]+` → `-`), при коллизии `-2`, `-3`.
- **OAuth-токены общие для всех экземпляров одного типа** (хранятся по типу: `get_token("twitch")`), настройки и прокси — по экземпляру.

### 3.4. Scheduler: опрос статусов

- Каждые `app.check_interval` секунд (по умолчанию 15; в UI минимум 5) для каждого `enabled` плагина вызывает `await asyncio.wait_for(plugin.get_status(), 15)`; обрабатывает плагины параллельно (`gather`).
- Успех → `status["platform"] = instance_id` → `emit("stream.status_checked", status)`; счётчик ошибок сбрасывается.
- Ошибка (исключение) → backoff: 1-я ошибка — просто повтор через `interval`; со 2-й пауза `min(interval * 2^(n-1), 600)` секунд; публикуется «фейковый» статус `{is_live: False, viewers: 0, custom_status: "⚠️ НЕТ СВЯЗИ", error: "<redacted>", checked_at}`.
- **Контракт для авторов плагинов:** `get_status()` должен **бросать исключение** при сетевом сбое, а не возвращать `is_live=False` (иначе ложное уведомление «ОФФЛАЙН»). Это прямо пояснено комментарием в `twitch/client.py`.
- `NotificationService` шлёт toast (plyer) только при смене `is_live`, с кулдауном 120 с на платформу.
- Twitch дополнительно получает мгновенные `stream.online/offline/channel.update` через EventSub WebSocket и публикует `stream.status_checked` сам.

### 3.5. Поток чат-сообщения (от платформы до экрана)

1. Чат-клиент платформы получает сырое событие, собирает `ChatMessage(id, platform=instance_id, author=ChatAuthor(...), text, timestamp_ms, is_history)`. Текст проходит `clean_redirect_links` (снятие редиректов YouTube/VK/Steam/…). Смайлы заменяются на `<img class="chat-emote" ...>` через `utils/emotes.py`.
2. `bus.emit("chat.message_received", msg.to_dict())`.
3. Подписчики:
   - `ChatService._on_message_received`: пишет ndjson-лог (в отдельном потоке), считает дубликаты по `platform:id` (только для ветки `!`-команд; обработчик команд сейчас пуст — закомментированный `!ping`).
   - `TTSService.on_message_received`: фильтры → очередь → озвучка (§9.5).
   - `StreamTailApp` (лямбда): если не `is_history` и сообщение не старше `start_time − 30 с` → `_broadcast_chat_message` → обогащение (§5.1) → `broadcast_chat_message_to_web` → все WS-клиенты (панель, оверлей, dock, публичные страницы).
   - Десктоп `ChatView` (если запущен GUI).
4. Клиенты (JS) отрисовывают сообщение, экранируя текст.

**История** (`is_history=True`): при подключении чат подгружает последние сообщения; их показывают только desktop-чат, а веб-клиенты, TTS и оверлей игнорируют (`if (!data.id || data.is_history ...) return`).

**Дедупликация:** ответственность плагина. У Twitch — `_processed_msg_ids` (LRU 1000) против повторной выдачи хвоста истории после реконнекта; у YouTube — по id и по ключу «автор+текст+10-секундное окно»; у custom — `_seen_ids`. Общий `ChatService.is_duplicate` **не блокирует** доставку другим подписчикам.

### 3.6. Отправка сообщения и «локальное эхо»

1. Клиент → `POST /api/chat/send {platform, text, reply_to}` или WS `{"action":"send", platform, text, reply_to}` или `send_global`.
2. `ChatService.send_message`: проверяет, что функция не отключена (`/tenor <ID>` при `chat_features.foxviewer_gifs=false` отбрасывается), находит плагин, зовёт `plugin.send_chat_message(text, reply_parent_msg_id=...)`.
3. Если успех → `_echo_locally`: для плагинов с `local_chat_echo_required = True` (Twitch, YouTube, Kick, GoodGame; у VK/RUTUBE/custom флаг не выставлен — проверь прежде чем рассчитывать на эхо) создаётся синтетическое сообщение `id="echo_<platform>_<ms>"` с автором «Вы»/логином владельца токена (`is_mod=True`), вызывается `plugin.register_sent_echo(msg_id, text)` и сообщение публикуется как обычное `chat.message_received`.
4. Когда платформа присылает настоящее сообщение-эхо, плагин узнаёт его (Twitch: сравнение текста за 30 с + автор == владелец токена; YouTube: `_sent_echoes` 15 с), **не публикует его второй раз** и эмитит `chat.message_id_updated {old_id: echo_..., new_id: реальный}` — UI подменяет id, и у сообщения начинает работать модерация (удаление/бан).
5. У платформ, где отправка по API возвращает настоящий id (YouTube, Kick, GoodGame, VK, RUTUBE), `register_sent_echo` сразу эмитит `id_updated` с `_last_real_id`. **Наблюдение (не проверено запуском):** `ChatService._echo_locally` вызывает `register_sent_echo` **до** публикации эхо-сообщения, поэтому `id_updated` может дойти до клиентов раньше самого сообщения (на клиенте `update_id` для неизвестного id — no-op). Если когда-нибудь будут жалобы «нельзя удалить своё сообщение» — начинать надо отсюда.

### 3.7. Изменение конфигурации «на лету»

`StreamTailApp.update_app_config(new_config)`:

1. подменяет содержимое живого `self.config` (`clear` + `update`), `save_config`;
2. `tts_service.config = config["tts"]`;
3. `plugin_manager.load_plugins()` (создаст новые экземпляры, обновит конфиги);
4. удаляет плагины, чьих ключей больше нет в `config["platforms"]` (`disable()` + `stop_chat_listener()`);
5. для остальных: `plugin.config = cfg`; `enabled` берётся из `cfg.get("enabled", name in platform_config)`; включённый новый/ранее выключенный плагин запускает `start_chat_listener`, выключенный — останавливает.

REST `PUT /api/config` дополнительно вычисляет, какие экземпляры надо **переподключить** (`restart_platform_chat`): для обычных платформ — при изменении ключей из таблицы `restart_keys` (`channel`, `broadcast_id`, `owner_id`, `channel_id`, `token`, `proxy_url` — набор свой для каждого типа); для `custom` — при любом изменении конфига экземпляра. **Если добавляешь настройку, влияющую на сокет/подключение, — добавь её ключ в `restart_keys` (`app/ui/web/routes.py`)**, иначе она применится только после перезапуска чата вручную.

---

## 4. Контракты данных

### 4.1. Сообщение чата

Python (`app/core/schemas.py`):

```python
@dataclass ChatAuthor: id:str, name:str, avatar_url:str|None, is_mod:bool, is_sub:bool, is_owner:bool, badges:list[str]
@dataclass ChatMessage: id:str, platform:str(instance_id), author:ChatAuthor, text:str, timestamp:int(мс), is_history:bool, is_event:bool=False, event_type:str|None=None
```

`to_dict()` отдаёт `{id, platform, author:{...}, text, timestamp, is_history}`; для системных событий дополнительно — `is_event: true` и `event_type`. `text` — **строка, в которой допустимы только теги `<img class="chat-emote" src=... alt=":имя:" title=...>`**; всё остальное — обычный текст (на клиенте экранируется).

Принятые значения `author.badges`: `"owner"`, `"moderator"`, `"subscriber"`, (`"bot"` учитывается TTS для пропуска ботов). UI показывает значки только для этих имён.

Обогащение перед отправкой в WebSocket (`StreamTailApp._broadcast_chat_message`) добавляет поля:

| Поле | Смысл |
|---|---|
| `channel` | slug/id канала (из плагина или конфига) — подпись источника в мультичате |
| `channel_label` | `platforms.<id>.display_name` (если задано) |
| `hide_from_overlay` | `overlay.hide_commands` И сообщение — команда (префиксы `overlay.command_prefixes`) И это не `/tenor` |
| `tenor_media` | `{id, gif, gif_hd, webm, mp4, width, height, alt}` если текст ровно `/tenor <ID>` и функция включена |
| `platform_color` | `#RRGGBB` из `brand_color`/`color` конфига или `brand_color` плагина |
| `platform_name` | `display_name` конфига или `plugin.display_name` |

### 4.2. Статус платформы (`get_status()` и событие `stream.status_checked`)

Минимум: `{"is_live": bool, "viewers": int, "title": str, "game": str}`; `platform` добавляет планировщик (= `instance_id`). Необязательные поля, которыми пользуется UI:

| Поле | Использование |
|---|---|
| `custom_status` | текст бейджа вместо «В ЭФИРЕ/ОФФЛАЙН» (напр. `🟡 НА ПОДГОТОВКЕ`) |
| `needs_publish` | показать кнопку «Начать эфир» → `POST /api/platforms/{p}/streams/publish` |
| `can_stop` | показать кнопку «Остановить эфир» → `.../streams/stop` |
| `error` | красная строка ошибки на карточке; ставится планировщиком при исключении |
| `lifecycle`, `likes`, `dislikes`, `channel_title`, `channel_id` | YouTube-специфика |
| `checked_at` | метка времени (при сбое) |

REST `GET /api/status` отдаёт `{instance_id: статус}` **только для включённых** плагинов; если статус ещё не получен — заглушка `custom_status: "⏳ ОЖИДАНИЕ"`.

### 4.3. WebSocket `/api/chat/ws`

Один и тот же сокет для панели, оверлея, dock и публичных страниц; сервер рассылает всем одно и то же.

**Сервер → клиент** (JSON):

| Форма | Когда |
|---|---|
| сообщение чата (поля §4.1 + обогащение) | новое живое сообщение; у платформенных событий `hide_from_overlay: true` — панель показывает их, оверлей пропускает |
| `{"action":"update_id","platform","old_id","new_id"}` | эхо получило реальный id |
| `{"action":"delete","platform","msg_id"}` | сообщение удалено |
| `{"action":"ban_user","platform","username"}` | пользователь забанен/таймаут (клиент помечает все его сообщения) |

**Клиент → сервер** (JSON, поле `action`):

| `action` | Поля | Эффект |
|---|---|---|
| `send` | `platform`, `text`, `reply_to?` | отправка в один чат |
| `send_global` | `text` | во все включённые чаты |
| `delete` | `platform`, `msg_id` | удалить сообщение |
| `timeout` | `platform`, `user_id`, `duration?` (сек; по умолчанию 600, зажимается в 1…1 209 600) | таймаут |
| `ban` | `platform`, `user_id` | бан |

Авторизация сокета: если задан `app.overlay_token` — обязателен query-параметр `?token=...` (сравнение `secrets.compare_digest`), иначе закрытие с кодом 1008. Ошибки разбора команд молча логируются на уровне DEBUG.

---

## 5. Конфигурация и хранилище

### 5.1. Где и как хранится

- SQLite-файл `streamtail.db` в каталоге данных (WAL). Таблицы: `settings(key PRIMARY KEY, value)` и `tokens(platform PRIMARY KEY, token_data)`.
- **Каждое значение — JSON, зашифрованный Fernet.** Ключ получается PBKDF2-HMAC-SHA256 (100 000 итераций, фиксированная соль `StreamTail_HWID_Salt_v2_2026`) из **аппаратного идентификатора** (Windows `MachineGuid`, macOS Hardware UUID, Linux `product_uuid`/`machine-id`; запасной вариант — случайный UUID в файле `.device_id`).
- Следствия для разработки:
  - БД **не переносится** между машинами: расшифровка не удаётся → ключ получает `None` (предупреждение в лог), `load_config()` создаёт конфиг по умолчанию заново, битые токены удаляются из БД.
  - Не пытайся читать БД внешними инструментами «как есть».
  - Чтение/запись — только через `app.utils.db` (`get_setting/set_setting/get_token/set_token/clear_token`). Данные кэшируются в памяти, `get_*` возвращает **deepcopy** — изменение результата на БД не влияет, пока не вызван `set_*`.
- Ключи таблицы `settings`: `app_config` (текущий конфиг), `profiles` (`{имя: конфиг}`), `active_profile` (по умолчанию `"Default"`), `hide_to_tray` (True), `hide_from_capture` (False), `theme_name`.
- `load_config()` отдаёт **активный профиль**, если `profiles` есть; иначе `app_config`; иначе создаёт и сохраняет значения по умолчанию. `save_config()` пишет и `app_config`, и профиль. Из веб-слоя сохранение идёт через `profile_manager.save_current_profile_config`.
- **Конфиг НЕ сливается с дефолтами при загрузке.** Профиль, созданный старой версией, может не содержать новых ключей. В Python-коде **всегда** читай через `.get(key, default)` (так сделано в `TTSService`, `AnnouncementService` и т.д.); веб-клиент добирает дефолты сам в `loadConfig()` (`app.js`).

### 5.2. Схема конфига (`config`)

```jsonc
{
  "app": {
    "check_interval": 15,            // сек, UI требует >= 5
    "version": "4.0.1",              // информационно
    "proxy_url": "",                 // глобальный прокси (см. §5.4)
    "overlay_token": "",             // токен доступа к API/WS/оверлею; пусто = защита выключена
    "remote_overlay_url": "https://pub.cmdev.pw/StreamTail/overlay.html"
  },
  "favorites": { "games": ["Just Chatting", "Разговоры", "Игры", "Retro"] },
  "platforms": {                      // ключ = instance_id, см. §3.3
    "twitch":   { "enabled": true, "channel": "", "client_id": "", "client_secret": "", "proxy_url": "" },
    "youtube":  { "enabled": true, "channel": "", "broadcast_id": "", "client_id": "", "client_secret": "", "proxy_url": "" },
    "livevk":   { "enabled": true, "owner_id": "", "client_id": "", "client_secret": "", "token": "", "proxy_url": "" },
    "kick":     { "enabled": true, "channel": "", "token": "", "proxy_url": "" },   // + client_id/client_secret для OAuth
    "rutube":   { "enabled": true, "channel_id": "", "broadcast_id": "", "token": "", "proxy_url": "" },
    "goodgame": { "enabled": true, "channel": "", "client_id": "", "client_secret": "", "proxy_url": "" },
    "custom__my-api": { /* см. §6.7 */ }
    // у не-custom экземпляров UI добавляет display_name и brand_color (#RRGGBB)
  },
  "tts": {
    "enabled": false, "provider": "edge",                 // "edge" | "google"
    "voice": "ru-RU-DmitryNeural",                        // для google — код языка, напр. "ru"
    "rate": "+0%", "volume": "+0%", "audio_device": "По умолчанию",
    "read_author": true, "template": "{author} пишет: {text}",
    "max_length": 150, "max_queue": 10,
    "skip_bots": true, "skip_commands": true, "command_prefixes": "!./?$#",
    "skip_duplicates": true, "duplicate_cooldown": 15,
    "blacklisted_users": "Nightbot, StreamElements, Moobot, WizeBot, Fossabot",
    "ignored_users": [],             // пополняется из контекстного меню десктопа
    "regex_filter": "",              // сообщения, подходящие под шаблон, НЕ озвучиваются
    "proxy_url": "",                 // отдельный прокси для TTS (только HTTP/HTTPS)
    "platforms": {},                 // {instance_id|тип: bool} озвучивать ли платформу (по умолчанию да)
    "platform_providers": {},        // {instance_id|тип: "edge"|"google"}
    "platform_voices": {}            // {instance_id|тип: голос}
  },
  "overlay": { "hide_commands": false, "command_prefixes": "!./?$#" },
  "chat_features": { "foxviewer_gifs": true },            // включает /tenor <ID> (имя ключа историческое)
  "announcements": { "discord_webhook_url": "", "telegram_bot_token": "", "telegram_chat_id": "", "template": "..." }
}
```

`command_prefixes`: если в строке есть запятая — это список через запятую (`"!, /"`), иначе каждый символ — отдельный префикс (`"!./?$#"`) — см. `text_utils.is_chat_command`.

### 5.3. Профили

`profile_manager`: профили живут в `settings["profiles"]`; `create_profile` копирует профиль `Default`; `clone`, `rename`, `delete` (последний удалить нельзя), `switch` = `set_active_profile_name` + `update_app_config(profile config)` + `restart_all_chats()`. REST: `/api/profiles` (POST создать, PATCH переименовать), `/api/profiles/clone`, `/api/profiles/switch`, `DELETE /api/profiles/{name}`.

### 5.4. Прокси (три уровня)

Значение `proxy_url` (в любом из мест) трактуется так (`http_client._normalize_proxy_setting`):

| Значение | Смысл |
|---|---|
| отсутствует / пусто | **наследовать**: для экземпляра → тип → `app.proxy_url` → системные переменные окружения (`trust_env`) |
| `none`, `-`, `disabled`, `откл`, `0` | **без прокси** (прямое подключение), даже если задан системный |
| URL (`http://…`, `socks5://user:pass@host:port`) | использовать этот прокси |

Порядок поиска для плагина: `platforms[instance_id].proxy_url` → `platforms[тип].proxy_url` → `app.proxy_url`. Для TTS сначала `tts.proxy_url`. Веб-UI показывает селектор «Системный / Без прокси / Свой прокси» и записывает `""` / `"disabled"` / URL. Учётные данные в URL маскируются в логах и в `/api/config`.

- HTTP: `http_client.create_client(proxy_url=plugin.proxy_url, timeout=...)` (контекстный менеджер). `proxy_url=None` → общий клиент приложения; `""` → принудительно напрямую.
- Сырые сокеты (IRC Twitch, WebSocket-чаты): `open_proxied_connection(...)` / `connect_via_proxy_sync(...)` (SOCKS5 с логином/паролем и HTTP CONNECT), `ws_connect_owned_sock(...)`.
- `edge-tts` (aiohttp) понимает **только HTTP(S)-прокси**; для SOCKS в логе выводится пояснительное предупреждение.

### 5.5. Секреты в REST

`GET /api/config` возвращает копию конфига, где значения ключей из `_SECRET_KEYS` (`client_secret`, `token`, `telegram_bot_token`, `discord_webhook_url`, `password`, `cookie(s)`, `session_token`, `access_token`, `refresh_token`, `api_key`, `authorization`) заменены на `********`, а `proxy_url` — на вариант без пароля. `PUT /api/config` вызывает `_restore_masked`: маска возвращается к прежнему значению. Это значит:

- **Новый секретный ключ в конфиге = добавить его имя в `_SECRET_KEYS`** (`app/ui/web/routes.py`), иначе он утечёт в браузер.
- В веб-форме для секретов: пустое поле + `data-secret-preserve="true"` → отправляется маска (секрет остаётся); кнопка «удалить» ставит `data-secret-clear="true"` и отправляет пустую строку.
- `overlay_token` в `_SECRET_KEYS` **не входит** и отдаётся в `/api/config` открытым (это ключ самой панели; панель сама показывает его в ссылках оверлея).

---

## 6. Платформы

### 6.1. Контракт `BasePlugin` (`app/plugins/base.py`)

Обязательно (`@abstractmethod`): `async get_status() -> dict`, `async set_title(title) -> str`, `async set_game(game) -> str`. Методы возвращают **строку-сообщение для пользователя** (показывается в toast), а не бросают исключение при ожидаемых отказах.

Необязательно (по умолчанию — «не поддерживается»): `create_stream(title, game, description) -> {"success":bool, "error"|"broadcast_id":...}`, `publish_stream() -> str`, `stop_stream() -> str`, `upload_thumbnail(image_path) -> str`, `start_chat_listener()`, `stop_chat_listener()`, `send_chat_message(text, reply_parent_msg_id) -> bool`, `delete_chat_message(id) -> bool`, `ban_chat_user(user_id, reason, duration) -> bool` (duration в секундах; `None` = перманентный бан), `pin_chat_message(id, duration) -> bool`.

Атрибуты/хуки: `enabled`, `config` (dict экземпляра), `name`, `instance_id`, `local_chat_echo_required: bool`, `proxy_url` (property), `get_icon_image()` (PIL 14×14 для desktop), `register_sent_echo(echo_id, text)` (вызывается из `ChatService`, если плагин его определил), `channel_slug`/`owner_id`/`broadcast_id`/`channel_id`/`display_name`/`brand_color` (по соглашению; их читают `routes.get_platforms`, `StreamTailApp._broadcast_chat_message`, `AnnouncementService`).

Типовая структура пакета платформы: `plugin.py` (класс `XxxPlugin(BasePlugin)`, свойства токена/канала, статус, действия) + `chat.py` (класс чат-клиента с `start()`/`stop()`/`send_message()`) + при необходимости `client.py` (REST-клиент). Токены берутся из `app.auth.token_store.get_token("<тип>")`.

### 6.2. Таблица возможностей

| | Twitch | YouTube | Kick | VK Видео Live | GoodGame | RUTUBE | custom |
|---|---|---|---|---|---|---|---|
| Статус/зрители | Helix + EventSub | Data API v3 (кэш 60 с) → запасной разбор публичной страницы | официальный API / веб | публичный `public_video_stream` | API v4 | публичный API + Studio | HTTP по шаблону |
| `set_title`/`set_game` | ✔ (категория по имени → `game_id`) | ✔ (категория → `categoryId`, по умолчанию 20) | ✔ (категория → `category_id`) | ✔ (Studio `manage/stream`) | ✔ (Read-Modify-Write) | ✔ | ✘ (заглушка) |
| Чтение чата | IRC TLS 6697 (анонимно `justinfanNNNNN`, если нет токена) | pytchat (поток) + запасной опрос API | Pusher WebSocket | pubsub WebSocket + опрос | WebSocket chat2 | опрос REST | WS или опрос |
| Отправка | IRC `PRIVMSG` (+ `reply-parent-msg-id`) | API `liveChat/messages` | офиц. API / веб-эндпоинты | REST | WebSocket | REST (+CSRF) | `send_url`/WS |
| Удаление / бан / таймаут | ✔ / ✔ / ✔ | ✔ / ✔ (удаление scraped-id требует сопоставления) | ✘ | ✔ / ✔ / ✔ (mute) | ✘ | ✘ | ✘ |
| Закрепление | ✔ (Helix pins) | ✘ (API не позволяет) | ✘ | ✔ | ✘ | ✘ | ✘ |
| Создать/редактировать/публиковать/остановить эфир | ✘ | ✔ все | ✘ | публикация + обложка | ✘ | ✔ все | ✘ |
| Обложка | ✘ | ✔ | ✘ | ✔ | ✘ | ✘ | ✘ |
| Локальное эхо (`local_chat_echo_required`) | ✔ | ✔ | ✔ | ✘ | ✔ | ✘ | ✘ |
| Авторизация | OAuth code | OAuth code (offline) | OAuth + PKCE или cookies | токен из браузера (`localStorage.auth`) или implicit OAuth | OAuth code | cookies Студии | заголовки из конфига |

Создание/редактирование трансляций через REST разрешено **только** для `youtube` и `rutube` (`routes.create_platform_stream`, `edit_platform_stream`, `select_platform_stream`).

### 6.3. Twitch (`app/platforms/twitch/`)

- `plugin.py` — `TwitchPlugin`; `client.py` — `TwitchHelixClient` (статус, смена названия/категории, pin/delete/ban); `chat.py` — `TwitchIRCClient`; `eventsub.py` — `TwitchEventSubClient`.
- Конфиг: `channel` (логин или ссылка `twitch.tv/…`, `@` допустим), `client_id`, `client_secret`. Если `channel` пуст — берётся логин владельца токена.
- Токен: `get_token("twitch")` → `{access_token, refresh_token, expires_at, client_id, client_secret, broadcaster_id, broadcaster_login}`. `_ensure_token_valid()` обновляет токен под `asyncio.Lock`.
- OAuth scopes (`twitch_auth.py`): `channel:manage:broadcast user:read:email chat:read chat:edit moderator:manage:chat_messages moderator:manage:banned_users`, `force_verify=true`.
- Чат: IRC с capability `tags commands membership`; смайлы: официальные (тег `emotes`) + 7TV/BTTV/FFZ (грузятся параллельно через `_preload_all_emotes`); история — `recent-messages.robotty.de` (лимит 50), с дедупликацией по id. Реконнект с backoff 5→120 с.
- Защита от инъекций в IRC: `send_message` вычищает `\r\n\x00` из текста и фильтрует имя канала/reply-id регулярками. **Сохраняй это при любых правках.**
- EventSub: WebSocket-сессия, подписки `stream.online`, `stream.offline`, `channel.update` (v2) регистрируются **параллельно** (Twitch закрывает сокет с 4003, если за 10 с нет подписок — это объяснено в комментарии).
- Модерация идёт через Helix с `moderator_id = broadcaster_id` (то есть работает, только когда токен принадлежит владельцу канала).

### 6.4. YouTube (`app/platforms/youtube/`)

- `plugin.py` (статус, управление, `extract_youtube_id`, `resolve_youtube_live_from_url`, `fetch_public_youtube_status`), `client.py` (`YouTubeApiClient`, весь REST Data API), `chat.py` (`YouTubeChatClient`, гибридный чат), `api_quota.py` (24-часовой «предохранитель» квоты).
- Конфиг: `channel` (имя/`@handle`/URL), `broadcast_id` (11-символьный id видео либо URL/handle — резолвится), `client_id`, `client_secret`.
- **Определение трансляции:** `broadcast_id` из конфига → `_auto_broadcast_id` → (только для экземпляра `youtube`) `token_data["broadcast_id"]` → поиск через API (`_fetch_broadcast_id`: live → ближайшая upcoming, публичные приоритетнее; кэш 60 с). Для дополнительных экземпляров `youtube__N` автопоиск **отключён** — нужно явно привязать трансляцию («Трансляции…» в панели).
- Завершённая трансляция (`lifecycle in complete/completed`) → автоматически выбирается следующая (`fetch_next_broadcast` + `select_broadcast`).
- Квота: при `quotaExceeded` включается «цепь» на 24 ч для данного `client_id` (`mark_quota_exceeded`); статус тогда берётся разбором публичной страницы просмотра. **Не добавляй лишних вызовов Data API без нужды** — квота дорогая.
- Чат гибридный: поток `pytchat` (форк `git+https://github.com/Vadim0102/pytchat.git`) быстро получает сообщения без квоты; если он неактивен — `_api_chat_poll_loop` опрашивает `liveChat/messages`. Сообщения pytchat имеют «scraped»-id; для удаления они сопоставляются с реальным API-id (`resolve_scraped_id`), после чего публикуется `chat.message_id_updated`.
- Категории: `_category_id_for(game)`: числовой id как есть; иначе подстрока (`игры/gaming/games`→20, `блоги/people`→22, `развлечения`→24, `музыка`→10, `образование`→27, `наука/технологии/tech`→28), по умолчанию **20**.
- OAuth: scope `youtube.force-ssl`, `access_type=offline`, `prompt=consent` (нужен `refresh_token`).

### 6.5. Kick, VK Видео Live, GoodGame, RUTUBE

**Kick** (`kick/plugin.py`, `kick/chat.py`). Два режима авторизации: официальный (`token`/OAuth Bearer → `api.kick.com/public/v1`) и неофициальный (cookies в поле `token`, `X-XSRF-TOKEN` из куки — обход Cloudflare для веб-эндпоинтов). `is_unofficial` определяется формой токена (`token_parser.is_cookie_format`). Чат — Pusher WebSocket (`wss://ws-us2.pusher.com/app/<PUSHER_APP_KEY>`), `chatroom_id`/`channel_id` резолвятся через несколько запасных URL. OAuth с PKCE (S256), scopes `user:read channel:read channel:write chat:write`. Модерации нет.

**VK Видео Live** (`livevk/`). Токен: поле `token` принимает (а) JSON из `localStorage["auth"]` (`{"accessToken":…}`), (б) cookies, (в) голый accessToken; `client_id` берётся оттуда же, из конфига или `vkplay.live`. Альтернатива — implicit OAuth (`vk_auth.py`, `response_type=token`, scope `channel:stream:settings`; refresh отсутствует). Заголовки: `X-App: streams_web`, `X-From-Id`. Название/категория меняются через Studio-эндпоинт `PUT /v1/channel/{owner}/manage/stream` (form-data, `title_data` — rich-text JSON). Чат: WebSocket `pubsub.live.vkvideo.ru` (протокол Centrifuge) + REST-опрос, много запасных URL, т.к. API нестабилен.

**GoodGame** (`goodgame/`). OAuth code flow (без PKCE) с refresh. Смена названия — **Read-Modify-Write** (платформа требует `title` и `gameId` одновременно). Чат — WebSocket `wss://chat-1.goodgame.ru/chat2/` (JSON: `auth`, `join`, `send_message`), смайлы `:name:` → `static.goodgame.ru/images/smiles/…`.

**RUTUBE** (`rutube/`). Всё через cookies Студии (`token`, любой формат: JSON/Netscape/raw → `token_parser`), CSRF из куки. `channel_id` — имя или числовой id (резолвится со страниц канала), `broadcast_id` — 32-символьный хэш. Статус — публичный API + Studio. Чат — REST-опрос `GET /api/chat/{id}` и `POST` отправки (`parent_id` для ответа). Создание/редактирование/публикация/остановка эфира реализованы; `custom_status` + `needs_publish`/`can_stop` вычисляются из `access_state`/`stream_state`.

Подробные карты эндпоинтов — `docs/api/*.md` (они описывают то, что **использует код**; при изменении эндпоинтов обновляй и их).

### 6.6. Нетривиальные общие приёмы (повторяются во всех платформах)

- **Свойства разбора ввода:** `channel_slug`/`owner_id` терпимы к ссылкам и `@`, приводят к нижнему регистру.
- **Backoff реконнекта:** `app.utils.reconnect.ReconnectBackoff` (5 → 120 с) — для новых сокет-клиентов используй его.
- **Сырой лог:** `app.utils.raw_log.write_raw(platform, payload, event=...)` пишет ndjson в `logs/raw/` с редакцией токенов — удобно для отладки формата событий платформы.
- **Белый список CDN смайлов** — `utils/emotes.py::ALLOWED_EMOTE_DOMAINS` (+ дубли в JS, §13). Любой новый источник смайлов = добавить домен во **все** списки.
- **Построение смайлов:** только `build_emote_img`, `replace_emote_words`, `replace_emote_substrings` (они экранируют атрибуты и не заходят внутрь готовых `<img>`).

### 6.7. «Своя платформа» (`platforms/custom/plugin.py`)

Универсальный плагин для любого HTTP/WS-сервиса. Создаётся в UI кнопкой «Добавить подключение → Своя платформа» (`instance_id = custom__<slug>`). Ключи конфига:

| Ключ | Значение по умолчанию | Назначение |
|---|---|---|
| `enabled`, `name`, `color`, `channel` | `true`, имя, `#89b4fa`, `""` | включение, отображаемое имя, цвет, слаг канала (подстановка `{channel}`) |
| `status_url`, `status_method`, `status_headers` | `""`, `GET`, `{}` | опрос статуса; пустой URL → «API статуса не настроен» |
| `status_live_path`, `status_title_path`, `status_game_path`, `status_viewers_path` | `is_live`, `title`, `game`, `viewers` | пути в JSON ответа (`a.b.0.c`, `*` — все элементы списка, `$` — корень) |
| `chat_mode` | `none` | `none` \| `websocket` \| `polling` |
| `chat_url`, `chat_method`, `chat_headers` | `""`, `GET`, `{}` | адрес чата (для WS допустимы только `ws://`/`wss://`, для HTTP — `http(s)`) |
| `chat_subscribe` | `{}` | сообщение-подписка, отправляется после подключения WS (dict/list/str, поддерживает `{channel}`, `{instance_id}`) |
| `poll_interval` | `5` | сек (зажимается 1…300) |
| `chat_messages_path`, `chat_id_path`, `chat_author_path`, `chat_text_path`, `chat_timestamp_path` | `""`, `id`, `author`, `text`, `timestamp` | разбор сообщений; автор — строка или объект `{name|username, id, badges}`; timestamp < 1e10 считается секундами |
| `send_url`, `send_method`, `send_headers`, `send_body` | `""`, `POST`, `{}`, `{"text":"{text}"}` | отправка; в шаблоне доступны `{text}`, `{channel}`, `{instance_id}`, `{reply_to}`; при `chat_mode=websocket` и открытом сокете шлёт в сокет |

Безопасность: `_url()` разрешает только `http/https` (и `ws/wss` для сокета) и требует host — импортированный чужой профиль не сможет читать `file://`. Подстановка `{var}` — **однопроходная**, значения повторно не разбираются (текст чата вида `{channel}` не превращается в подстановку). `set_title/set_game` у custom — заглушки.

---

## 7. Авторизация (`app/auth/`)

- `BaseOAuthHandler`: `REDIRECT_URI = http://localhost:19234/callback`. `authenticate()`: генерирует `state`, (опц.) PKCE S256, открывает браузер (`webbrowser.open`), ждёт колбэк `wait_for_oauth_code()`, сверяет `state`, обменивает код (`exchange_code`), сохраняет токен. Хуки: `_customize_auth_params(params)`, `_fetch_extra_token_data(access_token, client_id)` (Twitch → `broadcaster_id`; Kick → `broadcaster_login/id`).
- `oauth_server.wait_for_oauth_code(port=19234, timeout=120)` — временный asyncio TCP-сервер на `127.0.0.1`. Он же обслуживает **implicit flow VK**: страница с JS переписывает `#fragment` в query. Порт фиксирован → **одновременно возможна только одна авторизация**. На Windows подавляется безобидный `AssertionError` ProactorEventLoop.
- Токен-хранилище: `token_store.get_token/set_token/clear_token/is_token_valid(platform, buffer_seconds=300)`; `expires_at == 0` = бессрочный. Формат записи: `{access_token, refresh_token, expires_at, client_id, client_secret, ...доп.поля}`. Ключ — **тип** платформы в нижнем регистре (`"twitch"`, `"youtube"`, `"livevk"`, `"kick"`, `"goodgame"`).
- Модуль каждой платформы экспортирует `authenticate(client_id, client_secret)` и `refresh(client_id, client_secret, refresh_token)`. Плагины сами обновляют токен лениво через `_ensure_token_valid()` под lock.
- REST: `POST /api/auth {platform}` (нужен `client_id` и, кроме Kick, `client_secret` в конфиге); для YouTube после успеха делается проверочный вызов Data API (`api_check: ok|failed`). `GET /api/auth/status` → `{twitch, youtube, livevk, goodgame, kick}: bool` (RUTUBE авторизуется cookies и сюда не входит).
- Пошаговые инструкции регистрации приложений на платформах — `assets/instructions.txt` (показываются в десктопном диалоге «Инструкции»).

---
