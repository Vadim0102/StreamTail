import datetime
from datetime import timezone
import mimetypes
import os
import re
from app.platforms.youtube.api_quota import ensure_quota_available, mark_quota_exceeded, quota_error
from app.utils import http_client
from app.utils.log_redact import redact, redact_dict
from app.utils.logger import logger


def _safe_int(val, default: int = 0) -> int:
    """Безопасное приведение значения к целому числу без падения по ValueError/TypeError."""
    if val is None:
        return default
    try:
        if isinstance(val, (int, float)):
            return int(val)
        val_str = str(val).strip()
        return int(val_str) if val_str.isdigit() else default
    except Exception:
        return default


class YouTubeApiClient:
    def __init__(self, plugin):
        self.plugin = plugin
        self.live_chat_id = None
        self.live_chat_broadcast_id = None
        self.ended_broadcast_id = None

    @staticmethod
    def is_live_chat_ended(response) -> bool:
        try:
            errors = response.json().get("error", {}).get("errors", [])
            return any(item.get("reason") == "liveChatEnded" for item in errors)
        except (AttributeError, TypeError, ValueError):
            return False

    def _bind_live_chat_to_broadcast(self, broadcast_id: str) -> None:
        if self.live_chat_broadcast_id != broadcast_id:
            self.live_chat_id = None
            self.ended_broadcast_id = None
            self.live_chat_broadcast_id = broadcast_id

    @property
    def quota_key(self) -> str:
        return self.plugin.config.get("client_id") or self.plugin.token_data.get("client_id") or "default"

    @staticmethod
    def _response_detail(response) -> str:
        try:
            body = response.json()
        except ValueError:
            body = response.text
        if isinstance(body, dict):
            body = redact_dict(body)
        return redact(str(body))[:2000]

    async def _request(self, client, method: str, operation: str, url: str, **kwargs):
        ensure_quota_available(self.quota_key)
        headers = kwargs.pop("headers", {})
        if self.plugin.token:
            headers["Authorization"] = f"Bearer {self.plugin.token}"
        used_token = self.plugin.token
        response = await client.request(method, url, headers=headers, **kwargs)
        quota_message = quota_error(response)
        if quota_message:
            mark_quota_exceeded(quota_message, self.quota_key)
        if response.status_code == 401:
            logger.warning(f"YouTube Data API {operation} returned HTTP 401; attempting one OAuth token refresh.")
            if await self.plugin._force_token_refresh(force=True, rejected_token=used_token):
                ensure_quota_available(self.quota_key)
                headers["Authorization"] = f"Bearer {self.plugin.token}"
                response = await client.request(method, url, headers=headers, **kwargs)
                quota_message = quota_error(response)
                if quota_message:
                    mark_quota_exceeded(quota_message, self.quota_key)
                logger.info(f"YouTube Data API {operation} retry after token refresh returned HTTP {response.status_code}.")
            else:
                logger.error(f"YouTube Data API {operation} returned HTTP 401 and OAuth token refresh failed.")
        if response.status_code < 200 or response.status_code >= 300:
            logger.error(
                f"YouTube Data API {operation} failed: HTTP {response.status_code}; "
                f"response={self._response_detail(response)}"
            )
            if response.status_code == 401:
                raise RuntimeError(
                    f"YouTube Data API {operation} remains unauthorized after token refresh: "
                    f"{self._response_detail(response)}"
                )
        return response

    async def _get(self, client, operation: str, url: str, **kwargs):
        return await self._request(client, "GET", operation, url, **kwargs)

    @property
    def headers(self):
        return {"Authorization": f"Bearer {self.plugin.token}"}

    async def fetch_status(self, broadcast_id: str) -> dict:
        self._bind_live_chat_to_broadcast(broadcast_id)
        status = {
            "is_live": False, "viewers": 0, "title": "", "game": "",
            "likes": 0, "dislikes": 0, "custom_status": "",
            "needs_publish": False, "can_stop": False, "lifecycle": "",
            "channel_title": "", "channel_id": ""
        }

        if not broadcast_id:
            logger.warning("YouTube status lookup skipped: no broadcast/video ID is configured or resolved.")
            return status

        if self.plugin.token:
            try:
                async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=10.0) as client:
                    url = "https://youtube.googleapis.com/youtube/v3/liveBroadcasts"
                    resp = await self._get(
                        client,
                        f"liveBroadcasts.list(id={broadcast_id})",
                        url,
                        params={"part": "status,snippet", "id": broadcast_id},
                    )
                    if resp.status_code == 200:
                        data = resp.json()
                        if data.get("items"):
                            item = data["items"][0]
                            lifecycle = item["status"]["lifeCycleStatus"]
                            status["lifecycle"] = lifecycle
                            privacy = item["status"].get("privacyStatus", "public")

                            live_chat_id = item.get("snippet", {}).get("liveChatId")
                            if live_chat_id:
                                self.live_chat_id = live_chat_id
                            status["channel_id"] = item.get("snippet", {}).get("channelId", "")

                            status["is_live"] = (lifecycle == "live")
                            status["title"] = item["snippet"]["title"]
                            status["needs_publish"] = (privacy in ("private", "unlisted"))
                            status["can_stop"] = (lifecycle == "live")

                            if lifecycle in ("upcoming", "ready"):
                                status["custom_status"] = "🟡 НА ПОДГОТОВКЕ"
                            elif lifecycle == "live":
                                status["custom_status"] = "🟢 В ЭФИРЕ"
                            elif lifecycle in ("complete", "completed"):
                                status["custom_status"] = "🔴 ЗАВЕРШЕН"
                            else:
                                status["custom_status"] = "🔴 ОФФЛАЙН"
                            logger.info(
                                f"YouTube liveBroadcasts.list found ID={broadcast_id} "
                                f"lifecycle={lifecycle} privacy={privacy}."
                            )
                        else:
                            logger.warning(
                                f"YouTube liveBroadcasts.list returned no broadcasts for ID={broadcast_id}; "
                                f"response={self._response_detail(resp)}"
                            )
                    elif resp.status_code >= 400:
                        raise RuntimeError(
                            f"YouTube liveBroadcasts.list failed with HTTP {resp.status_code}: "
                            f"{self._response_detail(resp)}"
                        )
            except Exception as e:
                logger.error(f"YouTube liveBroadcasts status lookup failed: {redact(repr(e))}")
                raise

        try:
            async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=15.0) as client:
                video_url = "https://youtube.googleapis.com/youtube/v3/videos"
                v_resp = await self._get(
                    client,
                    f"videos.list(id={broadcast_id})",
                    video_url,
                    params={"part": "liveStreamingDetails,snippet,statistics", "id": broadcast_id},
                )
                if v_resp.status_code == 200:
                    v_data = v_resp.json()
                    if v_data.get("items"):
                        v_item = v_data["items"][0]
                        snippet = v_item.get("snippet", {})
                        lsd = v_item.get("liveStreamingDetails", {})
                        stats = v_item.get("statistics", {})
                        status["channel_title"] = snippet.get("channelTitle", "")
                        status["channel_id"] = snippet.get("channelId", "") or status["channel_id"]

                        live_content = snippet.get("liveBroadcastContent", "none")
                        is_live = (live_content == "live")

                        if not status["title"]:
                            status["title"] = snippet.get("title", "")

                        status["is_live"] = is_live
                        if is_live:
                            status["custom_status"] = "🟢 В ЭФИРЕ"
                        elif live_content == "upcoming":
                            status["custom_status"] = "🟡 НА ПОДГОТОВКЕ"
                        elif not status["custom_status"]:
                            status["custom_status"] = "🔴 ОФФЛАЙН"

                        status["viewers"] = _safe_int(lsd.get("concurrentViewers"))
                        status["likes"] = _safe_int(stats.get("likeCount"))
                        status["dislikes"] = _safe_int(stats.get("dislikeCount"))
                        status["game"] = snippet.get("categoryId", "")

                        live_chat_id = lsd.get("activeLiveChatId")
                        if live_chat_id:
                            self.live_chat_id = live_chat_id
                        logger.info(
                            f"YouTube videos.list found ID={broadcast_id} live={status['is_live']} "
                            f"category_id={status['game']} title_present={bool(status['title'])}."
                        )
                    else:
                        logger.warning(
                            f"YouTube videos.list returned no videos for ID={broadcast_id}; "
                            f"response={self._response_detail(v_resp)}"
                        )
                elif v_resp.status_code >= 400:
                    raise RuntimeError(
                        f"YouTube videos.list failed with HTTP {v_resp.status_code}: "
                        f"{self._response_detail(v_resp)}"
                    )
        except Exception as e:
            logger.error(f"YouTube videos status lookup failed for ID={broadcast_id}: {redact(repr(e))}")
            raise

        return status

    async def get_last_broadcast_details(self) -> dict:
        """Получает параметры самого последнего стрима с YouTube (даже созданного на сайте)."""
        try:
            async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=15.0) as client:
                resp = await self._get(
                    client,
                    "liveBroadcasts.list(last settings)",
                    "https://youtube.googleapis.com/youtube/v3/liveBroadcasts",
                    params={"part": "id,snippet,status,contentDetails", "broadcastStatus": "all", "maxResults": 5},
                )
                logger.info(
                    f"YouTube Data API liveBroadcasts.list(last settings) returned HTTP {resp.status_code}."
                )
                if resp.status_code == 200:
                    items = resp.json().get("items", [])
                    if items:
                        item = items[0]
                        b_id = item["id"]
                        snippet = item.get("snippet", {})
                        status = item.get("status", {})
                        content_details = item.get("contentDetails", {})

                        cat_id = "20"
                        v_resp = await self._get(
                            client,
                            f"videos.list(category lookup ID={b_id})",
                            "https://youtube.googleapis.com/youtube/v3/videos",
                            params={"part": "snippet", "id": b_id},
                        )
                        if v_resp.status_code == 200:
                            v_items = v_resp.json().get("items", [])
                            if v_items:
                                cat_id = v_items[0].get("snippet", {}).get("categoryId", "20")
                        else:
                            logger.error(
                                f"YouTube videos.list(category lookup ID={b_id}) failed: "
                                f"HTTP {v_resp.status_code}; response={self._response_detail(v_resp)}"
                            )

                        return {
                            "found": True,
                            "broadcast_id": b_id,
                            "title": snippet.get("title", ""),
                            "description": snippet.get("description", ""),
                            "category_id": cat_id,
                            "privacy": status.get("privacyStatus", "public"),
                            "latency": content_details.get("latencyPreference", "ultraLow")
                        }
                    logger.info(f"YouTube Data API found {len(items)} broadcasts for last-stream settings.")
                else:
                    logger.error(
                        f"YouTube Data API liveBroadcasts.list(last settings) failed: HTTP {resp.status_code}; "
                        f"response={self._response_detail(resp)}"
                    )
        except Exception as e:
            logger.error(f"YouTube last-stream settings lookup failed: {redact(repr(e))}")
        return {"found": False}

    async def edit_broadcast(self, broadcast_id: str, title: str = None, category_id: str = None, description: str = None, privacy: str = None) -> str:
        """Полное редактирование существующих параметров трансляции на YouTube."""
        try:
            async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=15.0) as client:
                url = f"https://youtube.googleapis.com/youtube/v3/liveBroadcasts?part=snippet,status&id={broadcast_id}"
                get_resp = await self._get(client, "liveBroadcasts.list(edit)", url)
                if get_resp.status_code != 200:
                    return f"YouTube: Ошибка чтения параметров стрима ({get_resp.status_code})"

                items = get_resp.json().get("items", [])
                if not items:
                    return "YouTube: Стрим не найден"

                item = items[0]
                snippet = item["snippet"]
                status = item["status"]

                if title is not None:
                    snippet["title"] = title
                if description is not None:
                    snippet["description"] = description
                if privacy is not None:
                    status["privacyStatus"] = privacy

                put_url = "https://youtube.googleapis.com/youtube/v3/liveBroadcasts?part=snippet,status"
                resp = await self._request(
                    client, "PUT", "liveBroadcasts.update(edit)", put_url,
                    json={"id": broadcast_id, "snippet": snippet, "status": status},
                )

                if category_id:
                    await self.update_category(broadcast_id, category_id)

                if resp.status_code in (200, 201):
                    return "YouTube: Стрим успешно отредактирован!"
                return f"YouTube Ошибка ({resp.status_code}): {resp.text[:150]}"
        except Exception as e:
            return f"YouTube Исключение при редактировании: {e!r}"

    async def fetch_broadcasts(self, active_only: bool = False, channel_name: str = "") -> list:
        broadcast_status = "active" if active_only else "all"
        try:
            async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=15.0) as client:
                resp = await self._get(
                    client,
                    f"liveBroadcasts.list(broadcastStatus={broadcast_status})",
                    "https://youtube.googleapis.com/youtube/v3/liveBroadcasts",
                    params={
                        "part": "id,snippet,status",
                        "broadcastStatus": broadcast_status,
                        "maxResults": 50,
                    },
                )
                if resp.status_code == 200:
                    items = resp.json().get("items", [])
                    if channel_name.strip():
                        # A configured target channel may belong to another account.
                        return await self.fetch_channel_videos(client, channel_name.strip())
                    broadcasts = [
                        {
                            "id": item["id"],
                            "title": item["snippet"]["title"],
                            "description": item["snippet"].get("description", ""),
                            "category_id": item["snippet"].get("categoryId", "20"),
                            "privacy": item["status"].get("privacyStatus", "public"),
                            "lifecycle": item["status"].get("lifeCycleStatus", ""),
                            "scheduled_start_time": item["snippet"].get("scheduledStartTime", ""),
                            "status": f"{item['status']['lifeCycleStatus']} | {item['status'].get('privacyStatus', 'public')}",
                            "managed": True,
                        }
                        for item in items
                    ]
                    logger.info(f"YouTube broadcast list request succeeded: {len(broadcasts)} broadcasts returned.")
                    return broadcasts
                raise RuntimeError(
                    f"YouTube liveBroadcasts.list failed with HTTP {resp.status_code}: "
                    f"{self._response_detail(resp)}"
                )
        except Exception as e:
            logger.error(f"YouTube broadcast list request failed: {redact(repr(e))}")
            raise

    async def fetch_channel_videos(self, client, channel_name: str) -> list[dict]:
        channel_value = channel_name.strip()
        channel_id_match = re.search(r"(?:youtube\.com/)?channel/(UC[\w-]+)", channel_value)
        handle_match = re.search(r"youtube\.com/@([^/?]+)", channel_value, re.IGNORECASE)
        username_match = re.search(r"youtube\.com/user/([^/?]+)", channel_value, re.IGNORECASE)
        custom_url_match = re.search(r"youtube\.com/c/([^/?]+)", channel_value, re.IGNORECASE)
        channel_id = channel_id_match.group(1) if channel_id_match else (
            channel_value if re.fullmatch(r"UC[\w-]+", channel_value) else ""
        )

        async def find_channel(params: dict, operation: str) -> str:
            response = await self._get(
                client,
                operation,
                "https://youtube.googleapis.com/youtube/v3/channels",
                params={"part": "id,snippet", **params},
            )
            if response.status_code != 200:
                raise RuntimeError(
                    f"YouTube {operation} failed with HTTP {response.status_code}: "
                    f"{self._response_detail(response)}"
                )
            items = response.json().get("items", [])
            return str(items[0].get("id") or "") if items else ""

        if not channel_id:
            handle = handle_match.group(1) if handle_match else (
                channel_value[1:] if channel_value.startswith("@") else ""
            )
            username = username_match.group(1) if username_match else ""
            if handle:
                channel_id = await find_channel({"forHandle": handle}, "channels.list(forHandle)")
            elif username:
                channel_id = await find_channel({"forUsername": username}, "channels.list(forUsername)")
            elif channel_value and not re.search(r"(?:watch\?v=|youtu\.be/|/live/)", channel_value):
                lookup_name = custom_url_match.group(1) if custom_url_match else channel_value
                channel_search = await self._get(
                    client,
                    "search.list(channel lookup)",
                    "https://youtube.googleapis.com/youtube/v3/search",
                    params={"part": "snippet", "type": "channel", "q": lookup_name, "maxResults": 10},
                )
                if channel_search.status_code != 200:
                    raise RuntimeError(
                        f"YouTube channel search failed with HTTP {channel_search.status_code}: "
                        f"{self._response_detail(channel_search)}"
                    )
                channels = channel_search.json().get("items", [])
                exact_match = next(
                    (
                        item for item in channels
                        if str(item.get("snippet", {}).get("title", "")).casefold() == lookup_name.casefold()
                    ),
                    channels[0] if channels else None,
                )
                if exact_match:
                    channel_id = str(exact_match.get("id", {}).get("channelId") or "")

        if not channel_id:
            return []

        response = await self._get(
            client,
            "search.list(channel videos)",
            "https://youtube.googleapis.com/youtube/v3/search",
            params={
                "part": "snippet",
                "type": "video",
                "channelId": channel_id,
                "order": "date",
                "maxResults": 50,
            },
        )
        if response.status_code != 200:
            raise RuntimeError(
                f"YouTube channel video search failed with HTTP {response.status_code}: "
                f"{self._response_detail(response)}"
            )
        videos = []
        for item in response.json().get("items", []):
            video_id = item.get("id", {}).get("videoId")
            snippet = item.get("snippet", {})
            if not video_id:
                continue
            live_state = snippet.get("liveBroadcastContent", "none")
            lifecycle = {"live": "live", "upcoming": "upcoming"}.get(live_state, "complete")
            videos.append({
                "id": video_id,
                "title": snippet.get("title", ""),
                "description": snippet.get("description", ""),
                "category_id": "",
                "privacy": "public",
                "lifecycle": lifecycle,
                "scheduled_start_time": snippet.get("publishedAt", ""),
                "status": {
                    "live": "Эфир идёт",
                    "upcoming": "Предстоящий эфир",
                }.get(live_state, "Видео канала"),
                "channel_title": snippet.get("channelTitle", ""),
                "managed": False,
            })
        return videos

    async def fetch_next_broadcast(self) -> dict | None:
        broadcasts = await self.fetch_broadcasts()
        live = [item for item in broadcasts if item.get("lifecycle") in ("live", "liveStarting")]
        if live:
            return live[0]

        upcoming = [
            item for item in broadcasts
            if item.get("lifecycle") in ("upcoming", "ready")
        ]
        if upcoming:
            public_upcoming = [item for item in upcoming if item.get("privacy") == "public"]
            if public_upcoming:
                upcoming = public_upcoming
            return min(
                upcoming,
                key=lambda item: item.get("scheduled_start_time") or "9999",
            )
        return None

    async def fetch_live_streams(self) -> list:
        try:
            async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=15.0) as client:
                url = "https://youtube.googleapis.com/youtube/v3/liveStreams"
                resp = await self._get(
                    client,
                    "liveStreams.list(mine=true)",
                    url,
                    params={"part": "id,snippet,cdn", "mine": "true", "maxResults": 25},
                )
                if resp.status_code == 200:
                    items = resp.json().get("items", [])
                    streams = [
                        {
                            "id": item["id"],
                            "title": item["snippet"]["title"],
                            "stream_key": item.get("cdn", {}).get("ingestionInfo", {}).get("streamName", "")
                        }
                        for item in items
                    ]
                    logger.info(f"YouTube live stream list request succeeded: {len(streams)} streams returned.")
                    return streams
                raise RuntimeError(
                    f"YouTube liveStreams.list failed with HTTP {resp.status_code}: "
                    f"{self._response_detail(resp)}"
                )
        except Exception as e:
            logger.error(f"YouTube live stream list request failed: {redact(repr(e))}")
            raise

    async def update_title(self, broadcast_id: str, title: str) -> str:
        async with http_client.create_client(proxy_url=self.plugin.proxy_url) as client:
            url = f"https://youtube.googleapis.com/youtube/v3/liveBroadcasts?part=snippet&id={broadcast_id}"
            current = await self._get(client, "liveBroadcasts.list(title update)", url)
            data = current.json()
            if not data.get("items"):
                return "YouTube: Трансляция не найдена"

            snippet = data["items"][0]["snippet"]
            snippet["title"] = title
            update_url = "https://youtube.googleapis.com/youtube/v3/liveBroadcasts?part=snippet"
            resp = await self._request(
                client, "PUT", "liveBroadcasts.update(title)", update_url,
                json={"id": broadcast_id, "snippet": snippet},
            )
            return "YouTube: Заголовок изменен" if resp.status_code == 200 else f"YouTube Ошибка: {resp.text}"

    async def update_category(self, broadcast_id: str, category_id: str) -> str:
        try:
            async with http_client.create_client(proxy_url=self.plugin.proxy_url) as client:
                url = f"https://youtube.googleapis.com/youtube/v3/videos?part=snippet&id={broadcast_id}"
                resp = await self._get(client, "videos.list(category update)", url)
                if resp.status_code != 200:
                    return f"YouTube Ошибка чтения метаданных: {resp.text}"

                data = resp.json()
                if not data.get("items"):
                    return "YouTube: Объект видеотрансляции не найден"

                video_item = data["items"][0]
                snippet = video_item["snippet"]
                snippet["categoryId"] = category_id

                update_url = "https://youtube.googleapis.com/youtube/v3/videos?part=snippet"
                update_resp = await self._request(
                    client, "PUT", "videos.update(category)", update_url,
                    json={"id": broadcast_id, "snippet": snippet},
                )
                if update_resp.status_code == 200:
                    return f"YouTube: Категория изменена на ID {category_id}"
                return f"YouTube Ошибка обновления категории: {update_resp.text}"
        except Exception as e:
            return f"YouTube Исключение при обновлении: {e!r}"

    async def create_broadcast(self, title: str, game_category_id: str, description: str, stream_id: str, latency: str,
                               is_shorts: bool) -> dict:
        if is_shorts:
            if "#shorts" not in title.lower():
                title = f"{title} #shorts"
            if "#shorts" not in description.lower():
                description = f"{description}\n\n#shorts"

        start_time = (datetime.datetime.now(timezone.utc) + datetime.timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")

        try:
            async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=20.0) as client:
                selected_stream_id = stream_id
                stream_key = ""

                if not selected_stream_id:
                    streams_url = "https://youtube.googleapis.com/youtube/v3/liveStreams"
                    streams_resp = await self._get(
                        client, "liveStreams.list(mine=true)", streams_url,
                        params={"part": "id,cdn", "mine": "true"},
                    )
                    if streams_resp.status_code == 200:
                        items = streams_resp.json().get("items", [])
                        if items:
                            selected_stream_id = items[0]["id"]
                            stream_key = items[0].get("cdn", {}).get("ingestionInfo", {}).get("streamName", "")
                else:
                    streams_url = "https://youtube.googleapis.com/youtube/v3/liveStreams"
                    streams_resp = await self._get(
                        client, f"liveStreams.list(id={selected_stream_id})", streams_url,
                        params={"part": "id,cdn", "id": selected_stream_id},
                    )
                    if streams_resp.status_code == 200:
                        items = streams_resp.json().get("items", [])
                        if items:
                            stream_key = items[0].get("cdn", {}).get("ingestionInfo", {}).get("streamName", "")

                if not selected_stream_id:
                    streams_url = "https://youtube.googleapis.com/youtube/v3/liveStreams"
                    create_stream_resp = await self._request(
                        client, "POST", "liveStreams.insert", streams_url,
                        params={"part": "snippet,cdn"},
                        json={
                            "snippet": {"title": "StreamTail Stream"},
                            "cdn": {"format": "1080p", "ingestionType": "rtmp"}
                        }
                    )
                    if create_stream_resp.status_code == 200:
                        stream_data = create_stream_resp.json()
                        selected_stream_id = stream_data["id"]
                        stream_key = stream_data.get("cdn", {}).get("ingestionInfo", {}).get("streamName", "")

                if not selected_stream_id:
                    return {"success": False, "error": "YouTube: Не удалось создать поток трансляции"}

                broadcast_url = "https://youtube.googleapis.com/youtube/v3/liveBroadcasts"
                payload = {
                    "snippet": {
                        "title": title,
                        "description": description or "Запланированная трансляция создана через StreamTail",
                        "scheduledStartTime": start_time
                    },
                    "status": {"privacyStatus": "private"},
                    "contentDetails": {
                        "latencyPreference": latency,
                        "enableAutoStart": True,
                        "enableAutoStop": True,
                        "monitorStream": {"enableMonitorStream": False}
                    }
                }
                b_resp = await self._request(
                    client, "POST", "liveBroadcasts.insert", broadcast_url,
                    params={"part": "snippet,status,contentDetails"}, json=payload,
                )
                if b_resp.status_code not in (200, 201):
                    return {"success": False, "error": f"YouTube: Ошибка создания события: {b_resp.text}"}

                broadcast_data = b_resp.json()
                broadcast_id = broadcast_data["id"]

                bind_url = "https://youtube.googleapis.com/youtube/v3/liveBroadcasts/bind"
                bind_resp = await self._request(
                    client, "POST", "liveBroadcasts.bind", bind_url,
                    params={"id": broadcast_id, "part": "id,contentDetails", "streamId": selected_stream_id},
                )
                if bind_resp.status_code != 200:
                    return {"success": False, "error": "YouTube: Ошибка связывания трансляции"}

                # Раньше game_category_id принимался, но нигде не применялся
                if game_category_id:
                    category_result = await self.update_category(broadcast_id, game_category_id)
                    if "Ошибка" in category_result or "Исключение" in category_result or "не найден" in category_result:
                        logger.warning(f"YouTube Client: категория не применена к новой трансляции: {category_result}")

                return {
                    "success": True,
                    "broadcast_id": broadcast_id,
                    "perm_key": stream_key,
                    "title": title
                }
        except Exception as e:
            return {"success": False, "error": f"YouTube: Ошибка при создании стрима: {e!r}"}

    async def publish_broadcast(self, broadcast_id: str) -> str:
        try:
            async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=20.0) as client:
                url = f"https://youtube.googleapis.com/youtube/v3/liveBroadcasts?part=snippet,status&id={broadcast_id}"
                current = await self._get(client, "liveBroadcasts.list(publish)", url)
                data = current.json()
                if not data.get("items"):
                    return "YouTube: Событие не найдено"

                item = data["items"][0]
                snippet = item["snippet"]
                status = item["status"]
                status["privacyStatus"] = "public"

                update_url = "https://youtube.googleapis.com/youtube/v3/liveBroadcasts?part=snippet,status"
                resp = await self._request(
                    client, "PUT", "liveBroadcasts.update(publish)", update_url,
                    json={"id": broadcast_id, "snippet": snippet, "status": status},
                )
                if resp.status_code == 200:
                    return "YouTube: Стрим успешно опубликован!"
                return f"YouTube: Ошибка публикации: {resp.text}"
        except Exception as e:
            return f"YouTube: Ошибка публикации: {e!r}"

    async def stop_broadcast(self, broadcast_id: str) -> str:
        try:
            async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=20.0) as client:
                transition_url = "https://youtube.googleapis.com/youtube/v3/liveBroadcasts/transition"
                resp = await self._request(
                    client, "POST", "liveBroadcasts.transition", transition_url,
                    params={"id": broadcast_id, "broadcastStatus": "complete", "part": "id,status"},
                )
                if resp.status_code == 200:
                    return "YouTube: Трансляция успешно завершена!"
                return f"YouTube: Ошибка завершения: {resp.text}"
        except Exception as e:
            return f"YouTube: Исключение при завершении трансляции: {e!r}"

    async def upload_thumbnail_image(self, broadcast_id: str, image_path: str) -> str:
        if not os.path.exists(image_path):
            return f"YouTube: Файл обложки '{image_path}' не найден"

        mime_type, _ = mimetypes.guess_type(image_path)
        if not mime_type:
            mime_type = "image/jpeg"

        try:
            with open(image_path, "rb") as f:
                image_data = f.read()

            headers = {
                "Authorization": f"Bearer {self.plugin.token}",
                "Content-Type": mime_type,
                "Content-Length": str(len(image_data))
            }

            async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=30.0) as client:
                url = "https://www.googleapis.com/upload/youtube/v3/thumbnails/set"
                resp = await self._request(
                    client, "POST", "thumbnails.set", url,
                    params={"videoId": broadcast_id}, headers=headers, content=image_data,
                )
                if resp.status_code == 200:
                    return "YouTube: Обложка трансляции успешно обновлена!"
                return f"YouTube: Ошибка загрузки обложки: {resp.text}"
        except Exception as e:
            return f"YouTube: Исключение при загрузке обложки: {e!r}"

    async def fetch_chat_history(self, broadcast_id: str) -> list:
        self._bind_live_chat_to_broadcast(broadcast_id)
        if not self.live_chat_id:
            try:
                async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=10.0) as client:
                    url = f"https://youtube.googleapis.com/youtube/v3/liveBroadcasts?part=snippet&id={broadcast_id}"
                    resp = await self._get(client, "liveBroadcasts.list(chat history)", url)
                    if resp.status_code == 200:
                        data = resp.json()
                        if data.get("items"):
                            self.live_chat_id = data["items"][0].get("snippet", {}).get("liveChatId")
            except Exception as e:
                if "quota" in str(e).lower():
                    raise
                logger.error(f"YouTube Client: не удалось получить liveChatId для истории: {e!r}")

        if not self.live_chat_id:
            return []

        try:
            async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=10.0) as client:
                url = "https://youtube.googleapis.com/youtube/v3/liveChat/messages"
                resp = await self._get(client, "liveChat.messages.list(history)", url, params={
                    "liveChatId": self.live_chat_id,
                    "part": "id,snippet,authorDetails",
                    "maxResults": 30
                })
                if resp.status_code == 200:
                    return resp.json().get("items", [])
                if self.is_live_chat_ended(resp):
                    self.live_chat_id = None
                    self.ended_broadcast_id = broadcast_id
        except Exception as e:
            if "quota" in str(e).lower():
                raise
            logger.error(f"YouTube Client: ошибка запроса истории чата: {e!r}")
        return []

    async def send_chat_message(self, broadcast_id: str, text: str, retry_on_auth: bool = True) -> str | None:
        self._bind_live_chat_to_broadcast(broadcast_id)
        if not self.live_chat_id:
            try:
                async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=10.0) as client:
                    url = f"https://youtube.googleapis.com/youtube/v3/liveBroadcasts?part=snippet&id={broadcast_id}"
                    resp = await self._get(client, "liveBroadcasts.list(chat message)", url)
                    if resp.status_code == 200:
                        data = resp.json()
                        if data.get("items"):
                            self.live_chat_id = data["items"][0].get("snippet", {}).get("liveChatId")
            except Exception as e:
                logger.error(f"YouTube Client: не удалось автоматически получить liveChatId: {e!r}")

        if not self.live_chat_id:
            logger.warning("YouTube Client: liveChatId не определен, отправка сообщения невозможна.")
            return None

        try:
            async with http_client.create_client(proxy_url=self.plugin.proxy_url) as client:
                url = "https://youtube.googleapis.com/youtube/v3/liveChat/messages?part=snippet"
                payload = {
                    "snippet": {
                        "type": "textMessageEvent",
                        "liveChatId": self.live_chat_id,
                        "textMessageDetails": {
                            "messageText": text
                        }
                    }
                }
                resp = await self._request(client, "POST", "liveChat.messages.insert", url, json=payload)

                if resp.status_code == 401 and retry_on_auth:
                    logger.info("YouTube Client: Токен отклонен (401). Запуск принудительного обновления и повторной отправки...")
                    if await self.plugin._force_token_refresh():
                        return await self.send_chat_message(broadcast_id, text, retry_on_auth=False)

                if resp.status_code in (200, 201):
                    return resp.json().get("id")
                else:
                    logger.error(f"YouTube Client: ошибка отправки сообщения (HTTP {resp.status_code}): {resp.text}")
                    return None
        except Exception as e:
            logger.exception(f"YouTube Client: критическая ошибка при отправке сообщения в liveChatId {self.live_chat_id}: {e!r}")
        return None

    async def resolve_scraped_id(self, scraped_id: str, cached_data: dict) -> str | None:
        if not self.live_chat_id:
            logger.warning("YouTube Client: liveChatId не определен, сопоставление невозможно.")
            return None

        target_author = cached_data.get("author_id")
        target_text = cached_data.get("text", "").strip().lower()

        try:
            async with http_client.create_client(proxy_url=self.plugin.proxy_url, timeout=10.0) as client:
                url = "https://youtube.googleapis.com/youtube/v3/liveChat/messages"
                resp = await self._get(client, "liveChat.messages.list(match)", url, params={
                    "liveChatId": self.live_chat_id,
                    "part": "id,snippet",
                    "maxResults": 75
                })
                if resp.status_code == 200:
                    items = resp.json().get("items", [])
                    for item in items:
                        snippet = item.get("snippet", {})
                        author_id = snippet.get("authorChannelId")

                        msg_text = ""
                        if "textMessageDetails" in snippet:
                            msg_text = snippet["textMessageDetails"].get("messageText", "")
                        else:
                            msg_text = snippet.get("displayMessage", "")

                        msg_text_clean = msg_text.strip().lower()

                        if author_id == target_author and (
                                msg_text_clean == target_text or target_text in msg_text_clean or msg_text_clean in target_text):
                            real_id = item.get("id")
                            if real_id:
                                logger.info(f"YouTube Client: Успешно сопоставили scraped ID {scraped_id} с реальным API ID {real_id}")
                                return real_id
                else:
                    logger.error(f"YouTube Client: ошибка сопоставления ID (HTTP {resp.status_code}): {resp.text}")
        except Exception as e:
            logger.error(f"YouTube Client: ошибка во время сопоставления ID: {e!r}")
        return None

    async def delete_message(self, message_id: str, retry_on_auth: bool = True) -> bool:
        try:
            async with http_client.create_client(proxy_url=self.plugin.proxy_url) as client:
                url = f"https://youtube.googleapis.com/youtube/v3/liveChat/messages?id={message_id}"
                resp = await self._request(client, "DELETE", "liveChat.messages.delete", url)

                if resp.status_code == 401 and retry_on_auth:
                    logger.info("YouTube Client: Токен отклонен (401) при удалении. Запуск обновления и повтор запроса...")
                    if await self.plugin._force_token_refresh():
                        return await self.delete_message(message_id, retry_on_auth=False)

                if resp.status_code != 204:
                    logger.error(f"YouTube Client: ошибка удаления сообщения {message_id} (HTTP {resp.status_code}): {resp.text}")
                    return False
                return True
        except Exception as e:
            logger.exception(f"YouTube Client: критическая ошибка удаления сообщения {message_id}: {e!r}")
            return False

    async def ban_user(self, user_id: str, reason: str = "", duration: int = None) -> bool:
        if not self.live_chat_id:
            logger.warning("YouTube Client: liveChatId не определен, блокировка невозможна.")
            return False

        ban_type = "temporary" if duration else "permanent"
        payload = {
            "snippet": {
                "liveChatId": self.live_chat_id,
                "type": ban_type,
                "bannedUserDetails": {
                    "channelId": str(user_id)
                }
            }
        }
        if duration:
            payload["snippet"]["banDurationSeconds"] = int(duration)

        try:
            async with http_client.create_client(proxy_url=self.plugin.proxy_url) as client:
                url = "https://www.googleapis.com/youtube/v3/liveChat/bans?part=snippet"
                resp = await self._request(client, "POST", "liveChat.bans.insert", url, json=payload)
                return resp.status_code in (200, 201)
        except Exception as e:
            logger.error(f"YouTube Client: ошибка блокировки пользователя {user_id}: {e!r}")
        return False
