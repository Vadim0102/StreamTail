import re
import json
import random
import time
import httpx
from app.plugins.base import BasePlugin
from app.auth.token_store import get_token, set_token
from app.utils.logger import logger
from app.utils import token_parser
from app.utils import http_client


class RutubePlugin(BasePlugin):
    def __init__(self, config=None):
        super().__init__(config)
        self._last_real_id = None
        self._cached_user_login = None
        self._cached_channel_id = None
        self._auto_broadcast_id = ""
        self._resolved_numeric_id = ""
        self._last_auth_warning = 0.0

        from app.platforms.rutube.chat import RutubeChatClient
        self.chat_client = RutubeChatClient(self)

    def get_icon_image(self):
        from PIL import Image, ImageDraw

        img = Image.new("RGBA", (14, 14), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)

        draw.rounded_rectangle([1, 2, 12, 11], radius=2, fill="#111111")
        draw.rectangle([4, 3, 5, 10], fill="white")
        draw.rectangle([5, 3, 8, 5], fill="white")
        draw.polygon([(5, 5), (9, 7), (5, 10)], fill="white")

        return img

    @property
    def token_data(self) -> dict:
        return get_token("rutube") or {}

    @property
    def channel_id(self) -> str:
        raw = self.config.get("channel_id", "").strip() or self.config.get("channel", "").strip()
        if not raw:
            raw = self._cached_channel_id or self.token_data.get("channel_id") or ""
        if not raw:
            return ""
        if "rutube.ru/" in raw:
            if "/channel/" in raw:
                raw = raw.split("/channel/")[-1].split("/")[0]
            elif "/person/" in raw:
                raw = raw.split("/person/")[-1].split("/")[0]
            elif "/plp/" in raw:
                raw = raw.split("/plp/")[-1].split("/")[0]
            elif "/u/" in raw:
                raw = raw.split("/u/")[-1].split("/")[0]
            elif "/video/" in raw:
                parts = [p for p in raw.split("/video/")[-1].strip("/").split("/") if p]
                if parts[0] == "person" and len(parts) > 1:
                    raw = parts[1]
                else:
                    raw = parts[-1]
            else:
                raw = raw.rstrip("/").split("/")[-1]
        if raw.startswith("@"):
            raw = raw[1:]
        return raw.strip()

    @property
    def token(self) -> str:
        return self.get_credential_secret() or self.config.get("token", "").strip()

    @property
    def chat_token(self) -> str:
        return self.get_credential_secret(chat=True) or self.token

    def _warn_stale_credentials(self, status_code: int, endpoint: str) -> None:
        if status_code not in (401, 403) or not self.token:
            return
        now = time.monotonic()
        if now - self._last_auth_warning < 300:
            return
        self._last_auth_warning = now
        logger.warning(
            f"RUTUBE: {endpoint} вернул HTTP {status_code}. Cookies/API-токен устарел "
            "или не имеет доступа; обновите credentials в настройках."
        )

    @property
    def broadcast_id(self) -> str:
        raw = self.config.get("broadcast_id", "").strip()
        if "rutube.ru/" in raw:
            if "/video/" in raw:
                raw = raw.split("/video/")[-1].rstrip("/").split("/")[-1]
        if not raw:
            raw = self._auto_broadcast_id
        return raw.strip()

    @property
    def headers(self) -> dict:
        return self._headers_for_token(self.token)

    @property
    def chat_headers(self) -> dict:
        return self._headers_for_token(self.chat_token)

    def _headers_for_token(self, token: str) -> dict:
        hdrs = {
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
            "Origin": "https://studio.rutube.ru",
            "Referer": "https://studio.rutube.ru/"
        }
        if token:
            cleaned_cookies = token_parser.parse_any_cookie_format(token)
            if token_parser.is_cookie_format(cleaned_cookies):
                hdrs["Cookie"] = cleaned_cookies
                csrf = token_parser.extract_cookie(cleaned_cookies, "csrftoken") or \
                       token_parser.extract_cookie(cleaned_cookies, "x-csrftoken")
                if csrf:
                    hdrs["X-CSRFToken"] = csrf
            else:
                hdrs["Authorization"] = f"Token {token}"
        return hdrs

    async def _auto_fetch_user_profile(self) -> str:
        if self._cached_channel_id:
            return self._cached_channel_id

        raw_token = self.token
        if raw_token:
            m_id = (
                re.search(r'person_id[":=]+(\d+)', raw_token, re.IGNORECASE) or
                re.search(r'channel_id[":=]+(\d+)', raw_token, re.IGNORECASE) or
                re.search(r'user_id[":=]+(\d+)', raw_token, re.IGNORECASE)
            )
            if m_id:
                cid = m_id.group(1).strip()
                self._cached_channel_id = cid
                tdata = self.token_data
                tdata["channel_id"] = cid
                set_token("rutube", tdata)
                logger.info(f"RUTUBE: Автоматически извлечен ID канала из кук: '{cid}'")
                return cid

        if self.token:
            try:
                async with http_client.create_client(proxy_url=self.proxy_url, timeout=10.0) as client:
                    url = "https://rutube.ru/api/v3/accounts/visitor/?client=wdp"
                    resp = await client.get(url, headers=self.headers)
                    if resp.status_code == 200:
                        data = resp.json()
                        cid = data.get("person_id") or data.get("id") or data.get("channel_id")
                        if cid:
                            self._cached_channel_id = str(cid)
                            tdata = self.token_data
                            tdata["channel_id"] = str(cid)
                            set_token("rutube", tdata)
                            logger.info(f"RUTUBE: Автоматически определен ID канала через API: '{cid}'")
                            return str(cid)
            except Exception as e:
                logger.debug(f"RUTUBE: Ошибка вызова visitor API: {e!r}")

            try:
                async with http_client.create_client(proxy_url=self.proxy_url, timeout=10.0) as client:
                    url = "https://studio.rutube.ru/api/v2/video/stream/owner/?page=1&per_page=20"
                    resp = await client.get(url, headers=self.headers)
                    if resp.status_code == 200:
                        data = resp.json()
                        results = data.get("results", []) if isinstance(data, dict) else data
                        if isinstance(results, list) and len(results) > 0:
                            first = results[0]
                            selected = next(
                                (item for item in results if str(item.get("stream_status", "")).lower() == "wait"),
                                None,
                            )
                            selected = selected or next(
                                (item for item in results if str(item.get("stream_status", "")).lower() == "actual"),
                                None,
                            )
                            if selected:
                                self._auto_broadcast_id = str(selected.get("id") or selected.get("video") or "")

                            cid = first.get("channel_id") or first.get("author", {}).get("id")
                            if cid:
                                self._cached_channel_id = str(cid)
                                return str(cid)
            except Exception as e:
                logger.debug(f"RUTUBE: Ошибка вызова Studio Stream API: {e!r}")

        return ""

    async def _resolve_numeric_channel_id(self) -> str:
        if not self.channel_id:
            await self._auto_fetch_user_profile()

        owner = self.channel_id
        if not owner:
            return ""
        if owner.isdigit():
            return owner
        if self._resolved_numeric_id:
            return self._resolved_numeric_id

        urls = [
            f"https://rutube.ru/channel/{owner}/",
            f"https://rutube.ru/u/{owner}/",
            f"https://rutube.ru/plp/{owner}/",
            f"https://rutube.ru/video/person/{owner}/"
        ]

        async with http_client.create_client(proxy_url=self.proxy_url, timeout=10.0) as client:
            for url in urls:
                try:
                    resp = await client.get(url, headers={
                        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
                    })
                    if resp.status_code == 200:
                        m_person = re.search(r'"personId"\s*:\s*(\d+)', resp.text) or \
                                   re.search(r'/api/video/person/(\d+)', resp.text) or \
                                   re.search(r'"author"\s*:\s*\{\s*"id"\s*:\s*(\d+)', resp.text)
                        if m_person:
                            self._resolved_numeric_id = m_person.group(1)
                            return self._resolved_numeric_id

                        m_stream = re.search(r'"id"\s*:\s*"([a-f0-9]{32})"', resp.text) or \
                                   re.search(r'/video/([a-f0-9]{32})', resp.text)
                        if m_stream and not self._auto_broadcast_id:
                            self._auto_broadcast_id = m_stream.group(1)
                except Exception:
                    pass

        return owner

    async def get_last_stream_settings(self) -> dict:
        """Получает параметры самого последнего стрима с сервера RUTUBE."""
        if not self.token:
            return {"found": False, "error": "Требуются куки или API токен"}

        try:
            async with http_client.create_client(proxy_url=self.proxy_url, timeout=10.0) as client:
                url = "https://studio.rutube.ru/api/v2/video/stream/owner/?page=1&per_page=20"
                resp = await client.get(url, headers=self.headers)
                if resp.status_code != 200:
                    logger.warning(
                        f"RUTUBE Студия: получение настроек последнего стрима вернуло статус {resp.status_code}: {resp.text[:200]!r}"
                    )
                    return {"found": False}

                data = resp.json()
                results = data.get("results", []) if isinstance(data, dict) else data
                if isinstance(results, list) and results:
                    last = results[0]
                    b_id = str(last.get("id") or last.get("video") or "")

                    if b_id:
                        detail_resp = await client.get(f"https://studio.rutube.ru/api/v2/video/stream/{b_id}/", headers=self.headers)
                        if detail_resp.status_code == 200:
                            d_data = detail_resp.json()
                            cat_val = d_data.get("category")
                            cat_id = cat_val.get("id") if isinstance(cat_val, dict) else cat_val
                            return {
                                "found": True,
                                "broadcast_id": b_id,
                                "title": d_data.get("title", ""),
                                "description": d_data.get("description", ""),
                                "category_id": cat_id or 22,
                                "is_adult": d_data.get("is_adult", False),
                                "is_hidden": d_data.get("is_hidden", False)
                            }
                        else:
                            logger.warning(
                                f"RUTUBE Студия: чтение деталей стрима {b_id} вернуло статус {detail_resp.status_code}: {detail_resp.text[:200]!r}"
                            )
        except Exception as e:
            logger.debug(f"RUTUBE: Ошибка получения настроек последнего стрима: {e!r}")
        return {"found": False}

    async def edit_stream_details(self, broadcast_id: str, title: str = None, category_id: int = None, description: str = None, is_adult: bool = None, is_hidden: bool = None) -> str:
        """Редактирует параметры существующего стрима на RUTUBE."""
        if not self.token:
            return "RUTUBE: Нет токена авторизации"

        kwargs = {}
        if title is not None:
            kwargs["title"] = title
        if category_id is not None:
            kwargs["category"] = category_id
        if description is not None:
            kwargs["description"] = description
        if is_adult is not None:
            kwargs["is_adult"] = is_adult
        if is_hidden is not None:
            kwargs["is_hidden"] = is_hidden

        return await self._update_stream_info(broadcast_id, **kwargs)

    async def get_status(self):
        status = {
            "is_live": False,
            "viewers": 0,
            "title": "",
            "game": "",
            "likes": 0,
            "dislikes": 0,
            "custom_status": "",
            "needs_publish": False,
            "can_stop": False
        }

        if not self.channel_id and not self.broadcast_id:
            await self._auto_fetch_user_profile()

        if not self.broadcast_id and self.token:
            await self.get_broadcasts()

        if not self.channel_id and not self.broadcast_id:
            return status

        if self.broadcast_id:
            try:
                async with http_client.create_client(proxy_url=self.proxy_url, timeout=10.0) as client:
                    stream_url = f"https://studio.rutube.ru/api/v2/video/stream/{self.broadcast_id}/"
                    resp = await client.get(stream_url, headers=self.headers)
                    if resp.status_code in (401, 403):
                        self._warn_stale_credentials(resp.status_code, "Studio API")

                    vote_url = f"https://studio.rutube.ru/api/numerator/video/{self.broadcast_id}/vote"
                    vote_resp = await client.get(vote_url, headers=self.headers)

                    likes = 0
                    dislikes = 0
                    if vote_resp.status_code == 200:
                        try:
                            vote_data = vote_resp.json()
                            if isinstance(vote_data, dict):
                                likes = vote_data.get("positive", 0)
                                dislikes = vote_data.get("negative", 0)
                        except Exception:
                            pass

                    if resp.status_code == 200:
                        stream_data = resp.json()

                        stream_state = stream_data.get("stream_status", "wait")
                        access_state = stream_data.get("access_status", "private")

                        is_live = (stream_state == "actual")
                        needs_publish = (access_state == "private" and stream_state == "wait")
                        can_stop = (stream_state == "actual")

                        if stream_state == "wait":
                            custom_status = "🟡 НА ПОДГОТОВКЕ"
                        elif stream_state == "actual":
                            custom_status = "🟢 В ЭФИРЕ"
                        elif stream_state == "done":
                            custom_status = "🔴 ЗАВЕРШЕН"
                        else:
                            custom_status = "🔴 ОФФЛАЙН"

                        category_val = stream_data.get("category")
                        category_name = "Разное"

                        if isinstance(category_val, dict):
                            category_name = category_val.get("name", "Разное")

                        viewers = 0
                        numeric_id = await self._resolve_numeric_channel_id()
                        if is_live and numeric_id:
                            try:
                                url_person = f"https://rutube.ru/api/video/person/{numeric_id}/"
                                person_resp = await client.get(url_person, headers=self.headers)
                                if person_resp.status_code == 200:
                                    results = person_resp.json().get("results", [])
                                    for item in results:
                                        if isinstance(item, dict) and str(item.get("id")) == str(self.broadcast_id):
                                            viewers = item.get("viewers_count", 0)
                                            break
                            except Exception:
                                pass

                        status.update({
                            "is_live": is_live,
                            "viewers": viewers,
                            "title": stream_data.get("title", ""),
                            "game": category_name,
                            "likes": likes,
                            "dislikes": dislikes,
                            "custom_status": custom_status,
                            "needs_publish": needs_publish,
                            "can_stop": can_stop
                        })
                        return status
            except (httpx.RemoteProtocolError, httpx.ReadError) as e:
                logger.debug(f"RUTUBE Studio API: мягкий сброс соединения сервером: {e!r}")
                # Пробрасываем исключение дальше, чтобы планировщик распознал это как
                # временный сбой сети (с ретраем/backoff), а не как реальный переход
                # трансляции в оффлайн — иначе на каждый сетевой сбой будет улетать
                # ложное уведомление "Rutube теперь ОФФЛАЙН", хотя стрим всё ещё идёт.
                raise
            except Exception as e:
                logger.debug(f"RUTUBE Studio API: ошибка опроса broadcast_id {self.broadcast_id}: {e!r}")
                raise

        return status

    async def get_broadcasts(self) -> list:
        if not self.token:
            return []

        try:
            async with http_client.create_client(proxy_url=self.proxy_url, timeout=10.0) as client:
                url = "https://studio.rutube.ru/api/v2/video/stream/owner/?page=1&per_page=20"
                resp = await client.get(url, headers=self.headers)

                if resp.status_code != 200:
                    self._warn_stale_credentials(resp.status_code, "список Studio-трансляций")
                    logger.warning(
                        f"RUTUBE Студия: список трансляций вернул статус {resp.status_code}: {resp.text[:200]!r}"
                    )
                    return []

                data = resp.json()
                results = data.get("results", []) if isinstance(data, dict) else data
                if not isinstance(results, list) or not results:
                    logger.debug("RUTUBE Студия: список трансляций пуст (0 записей на сервере).")
                    return []

                res_list = []
                for item in results:
                    category = item.get("category")
                    if isinstance(category, dict):
                        category = category.get("id")
                    if not (item.get("id") or item.get("video")):
                        continue
                    res_list.append({
                        "id": str(item.get("id") or item.get("video") or ""),
                        "title": item.get("title", "Без названия"),
                        "description": item.get("description", ""),
                        "category_id": category or 22,
                        "is_adult": item.get("is_adult", False),
                        "is_hidden": item.get("is_hidden", False),
                        "status": item.get("stream_status", "offline"),
                    })

                if not str(self.config.get("broadcast_id") or "").strip():
                    waiting = next((item for item in res_list if str(item["status"]).lower() == "wait"), None)
                    active = next(
                        (item for item in res_list if str(item["status"]).lower() in ("actual", "live", "online")),
                        None,
                    )
                    selected = waiting or active
                    self._auto_broadcast_id = selected["id"] if selected else ""

                return res_list

        except Exception as ex:
            logger.debug(f"RUTUBE Студия: Сбой получения приватного списка трансляций: {ex!r}")
            return []

    async def _update_stream_info(self, broadcast_id: str, **kwargs) -> str:
        try:
            async with http_client.create_client(proxy_url=self.proxy_url, timeout=10.0) as client:
                get_url = f"https://studio.rutube.ru/api/v2/video/stream/{broadcast_id}/"
                get_resp = await client.get(get_url, headers=self.headers)
                if get_resp.status_code != 200:
                    return f"RUTUBE: Ошибка чтения параметров ({get_resp.status_code}): {get_resp.text[:100]}"

                stream_data = get_resp.json()

                for k, v in kwargs.items():
                    stream_data[k] = v

                category_val = stream_data.get("category")
                if isinstance(category_val, dict):
                    category_id = category_val.get("id")
                else:
                    category_id = category_val

                payload = {
                    "title": stream_data.get("title", ""),
                    "category": category_id,
                    "description": stream_data.get("description", ""),
                    "hide_chat": stream_data.get("hide_chat", False),
                    "push_auto_start": stream_data.get("push_auto_start", False),
                    "is_donate_allowed": stream_data.get("is_donate_allowed", False),
                    "is_adult": stream_data.get("is_adult", False),
                    "is_hidden": stream_data.get("is_hidden", False),
                    "is_chat_saved": stream_data.get("is_chat_saved", True)
                }

                post_url = f"https://studio.rutube.ru/api/v2/video/stream/{broadcast_id}/"
                post_resp = await client.post(post_url, headers=self.headers, json=payload)

                if post_resp.status_code in (200, 201, 204):
                    return "RUTUBE: Настройки трансляции успешно обновлены"
                return f"RUTUBE Ошибка ({post_resp.status_code}): {post_resp.text[:150]}"
        except Exception as e:
            return f"RUTUBE Исключение при записи: {e!r}"

    async def set_title(self, title: str) -> str:
        if not self.token:
            return "RUTUBE: Смена названия недоступна (требуется API Token или Cookies)"

        broadcast_id = self.broadcast_id
        if not broadcast_id:
            broadcasts = await self.get_broadcasts()
            if not broadcasts:
                return "RUTUBE: Активные трансляции не найдены"
            broadcast_id = broadcasts[0]["id"]

        return await self._update_stream_info(broadcast_id, title=title)

    async def set_game(self, game: str) -> str:
        if not self.token:
            return "RUTUBE: Смена категории недоступна (требуется API Token или Cookies)"

        category_id = None
        try:
            async with http_client.create_client(proxy_url=self.proxy_url, timeout=10.0) as client:
                cat_url = "https://rutube.ru/api/video/category/"
                cat_resp = await client.get(cat_url)
                if cat_resp.status_code == 200:
                    raw_data = cat_resp.json()
                    # Универсальное извлечение списка категорий независимо от структуры ответа
                    categories_list = (
                        raw_data if isinstance(raw_data, list)
                        else raw_data.get("results", []) if isinstance(raw_data, dict)
                        else []
                    )
                    for cat in categories_list:
                        if isinstance(cat, dict) and game.lower() in cat.get("name", "").lower():
                            category_id = cat.get("id")
                            break
        except Exception as e:
            logger.debug(f"RUTUBE: Ошибка поиска категории: {e!r}")

        if not category_id:
            return f"RUTUBE: Категория '{game}' не найдена в каталоге"

        broadcast_id = self.broadcast_id
        if not broadcast_id:
            broadcasts = await self.get_broadcasts()
            if not broadcasts:
                return "RUTUBE: Трансляции не найдены"
            broadcast_id = broadcasts[0]["id"]

        return await self._update_stream_info(broadcast_id, category=category_id)

    async def create_stream(self, title: str, game: str = "22", description: str = "", is_adult: bool = False, is_hidden: bool = False) -> dict:
        if not self.token:
            return {"success": False, "error": "RUTUBE: Требуется API токен или Cookies"}

        category_id = 22
        if str(game).isdigit():
            category_id = int(game)
        else:
            try:
                async with http_client.create_client(proxy_url=self.proxy_url, timeout=10.0) as client:
                    cat_url = "https://rutube.ru/api/video/category/"
                    cat_resp = await client.get(cat_url)
                    if cat_resp.status_code == 200:
                        raw_data = cat_resp.json()
                        # Универсальное извлечение списка категорий независимо от структуры ответа
                        categories_list = (
                            raw_data if isinstance(raw_data, list)
                            else raw_data.get("results", []) if isinstance(raw_data, dict)
                            else []
                        )
                        for cat in categories_list:
                            if isinstance(cat, dict) and game.lower() in cat.get("name", "").lower():
                                category_id = cat.get("id")
                                break
            except Exception as e:
                logger.debug(f"RUTUBE: Ошибка поиска категории стрима: {e!r}")

        headers = dict(self.headers)
        headers["Idempotency-Key"] = f'"{random.randint(10 ** 19, 10 ** 20 - 1)}"'
        headers["Content-Type"] = "application/json"

        payload = {
            "stream_status": "wait",
            "title": title,
            "description": description,
            "category": int(category_id),
            "is_adult": is_adult,
            "is_hidden": is_hidden
        }

        try:
            async with http_client.create_client(proxy_url=self.proxy_url, timeout=10.0) as client:
                create_url = "https://studio.rutube.ru/api/v2/video/create/stream/"
                resp = await client.post(create_url, headers=headers, json=payload)

                if resp.status_code not in (200, 201):
                    return {"success": False, "error": f"Ошибка создания ({resp.status_code}): {resp.text[:100]}"}

                data = resp.json()
                broadcast_id = data.get("video")
                if not broadcast_id:
                    return {"success": False, "error": "RUTUBE API не вернул ID созданной трансляции"}

                permkey_url = f"https://studio.rutube.ru/api/v1/video/stream/{broadcast_id}/permkey/"
                headers_pk = dict(self.headers)
                headers_pk["Idempotency-Key"] = f'"{random.randint(10 ** 19, 10 ** 20 - 1)}"'
                headers_pk["Content-Type"] = "application/json"

                perm_resp = await client.post(permkey_url, headers=headers_pk, json={"is_active": True})
                perm_key = ""
                if perm_resp.status_code == 200:
                    perm_key = perm_resp.json().get("perm_key", "")

                return {
                    "success": True,
                    "broadcast_id": broadcast_id,
                    "perm_key": perm_key,
                    "title": title
                }
        except Exception as e:
            return {"success": False, "error": f"Исключение при обращении к API RUTUBE: {e!r}"}

    async def publish_stream(self) -> str:
        if not self.token:
            return "RUTUBE: Смена статуса недоступна (требуется API Token или Cookies)"

        broadcast_id = self.broadcast_id
        if not broadcast_id:
            broadcasts = await self.get_broadcasts()
            if not broadcasts:
                return "RUTUBE: Активные трансляции не найдены"
            broadcast_id = broadcasts[0]["id"]

        headers = dict(self.headers)
        headers["Idempotency-Key"] = f'"{random.randint(10 ** 19, 10 ** 20 - 1)}"'
        headers["Content-Type"] = "application/json"

        try:
            async with http_client.create_client(proxy_url=self.proxy_url, timeout=10.0) as client:
                url = f"https://studio.rutube.ru/api/v2/video/stream/{broadcast_id}/"
                resp = await client.post(url, headers=headers, json={"access_status": "public"})
                if resp.status_code == 200:
                    return "RUTUBE: Трансляция успешно опубликована!"
                return f"RUTUBE Ошибка публикации ({resp.status_code}): {resp.text[:100]}"
        except Exception as e:
            return f"RUTUBE Исключение при публикации: {e!r}"

    async def stop_stream(self) -> str:
        if not self.token:
            return "RUTUBE: Завершение трансляции недоступно (требуется API Token или Cookies)"

        broadcast_id = self.broadcast_id
        if not broadcast_id:
            broadcasts = await self.get_broadcasts()
            if not broadcasts:
                return "RUTUBE: Активные трансляции не найдены"
            broadcast_id = broadcasts[0]["id"]

        headers = dict(self.headers)
        headers["Idempotency-Key"] = f'"{random.randint(10 ** 19, 10 ** 20 - 1)}"'
        headers["Content-Type"] = "application/json"

        try:
            async with http_client.create_client(proxy_url=self.proxy_url, timeout=10.0) as client:
                url = f"https://studio.rutube.ru/api/v2/video/stream/{broadcast_id}/"
                resp = await client.post(url, headers=headers, json={"stream_status": "done"})
                if resp.status_code == 200:
                    return "RUTUBE: Трансляция успешно завершена!"
                return f"RUTUBE Ошибка завершения ({resp.status_code}): {resp.text[:100]}"
        except Exception as e:
            return f"RUTUBE Исключение при завершении: {e!r}"

    # ── Методы чата ──

    async def start_chat_listener(self):
        await self.chat_client.start()

    async def stop_chat_listener(self):
        await self.chat_client.stop()

    async def send_chat_message(self, text: str, reply_parent_msg_id: str = None) -> bool:
        return await self.chat_client.send_message(text, reply_parent_msg_id=reply_parent_msg_id)

    def register_sent_echo(self, echo_id: str, text: str = ""):
        if self._last_real_id:
            from app.core.service_container import container
            bus = container.get("event_bus")
            if bus:
                bus.emit("chat.message_id_updated", {
                    "platform": self.instance_id,
                    "old_id": echo_id,
                    "new_id": self._last_real_id
                })
            self._last_real_id = None

    async def _fetch_user_login(self) -> str:
        if self._cached_user_login:
            return self._cached_user_login

        if self.token:
            try:
                async with http_client.create_client(proxy_url=self.proxy_url, timeout=10.0) as client:
                    url = "https://rutube.ru/api/v3/accounts/visitor/?client=wdp"
                    resp = await client.get(url, headers=self.headers)
                    if resp.status_code == 200:
                        name = resp.json().get("name")
                        if name:
                            self._cached_user_login = name
                            return name
            except Exception:
                pass

        return self.channel_id
