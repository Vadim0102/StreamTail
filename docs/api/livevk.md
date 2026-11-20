# VK Video Live API Map

Пакет интеграции совместим с трансляциями VK Видео Live и платформой VK Play Live.

## 1. Чтение статуса (Публичный продакшн эндпоинт)
* **Запрос**: `GET https://api.live.vkvideo.ru/v1/blog/{owner_id}/public_video_stream`
* **Ответ**:
  ```json
  {
    "isOnline": true,
    "title": "Название трансляции",
    "category": {
      "id": "31b402fb-...",
      "title": "Dota 2"
    },
    "count": {
      "viewers": 150
    }
  }
  ```

## 2. Поиск категорий
* **Запрос**: `GET https://api.live.vkvideo.ru/v1/public_video_stream/category/?search={game_name}`
* **Ответ**:
  ```json
  {
    "data": [
      {
        "id": "aa7162db-...",
        "title": "Dota 2"
      }
    ]
  }
  ```

## 3. Обновление стрима (Защищенный Студийный эндпоинт)
* **Метод**: `PUT`
* **Запрос**: `https://api.live.vkvideo.ru/v1/channel/{owner_id}/manage/stream`
* **Заголовки**:
  * `Authorization: Bearer <accessToken_из_localStorage>`
  * `X-From-Id: vkplay.live` (Официальный Client ID сайта)
  * `Content-Type: application/x-www-form-urlencoded`
* **Тело запроса (Form-Data)**:
  * `category_id`: `"aa7162db-..."`
  * `title_data`: Сериализованный в JSON блок rich-text текста VK Video:
    ```json
    [{"type":"text","content":"[\"Stream title\",\"unstyled\",[]]","modificator":""}]
    ```

## 4. Чат и смайлы

Чат использует Centrifugo WebSocket с глобальным JWT, а HTTP-эндпоинты
`/v1/blog/{owner}/public_video_stream/chat/user/` и публичного канала помогают
определить каналы подписки. Смайлы могут приходить в блоках `smile`/`emoji`/
`emote` с URL верхнего уровня или внутри поля `image`; StreamTail преобразует
их в разрешённый `<img class="chat-emote">`, а не сериализует объект в текст.

Ответ `401` от chat/user или API каналов означает, что cookies/API credentials
устарели либо не имеют доступа. Чат логирует предупреждение не чаще одного
раза в пять минут; получение публичного WebSocket JWT само по себе не
подтверждает действительность пользовательской сессии.
