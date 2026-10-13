import asyncio
import hashlib
import time
from typing import Any

from app.auth.base_oauth import BaseOAuthHandler
from app.auth.token_store import get_token
from app.platforms.youtube.api_quota import ensure_quota_available, mark_quota_exceeded, quota_error
from app.utils.http_client import create_client
from app.utils.log_redact import redact
from app.utils.logger import logger


class YouTubeOAuthHandler(BaseOAuthHandler):
    def __init__(self) -> None:
        super().__init__(
            platform_name="YouTube",
            auth_url="https://accounts.google.com/o/oauth2/v2/auth",
            token_url="https://oauth2.googleapis.com/token",
            scopes="https://www.googleapis.com/auth/youtube.force-ssl",
        )

    def _customize_auth_params(self, params: dict[str, Any]) -> None:
        params["access_type"] = "offline"
        params["prompt"] = "consent"


_handler = YouTubeOAuthHandler()
_broadcast_discovery_lock = asyncio.Lock()
_broadcast_discovery_cache: dict[str, tuple[str, float]] = {}


async def authenticate(client_id: str, client_secret: str) -> bool:
    return await _handler.authenticate(client_id, client_secret)


async def refresh(client_id: str, client_secret: str, refresh_token: str) -> bool:
    return await _handler.refresh(client_id, client_secret, refresh_token)


async def _refresh_discovery_token(rejected_token: str) -> str:
    token_data = get_token("youtube") or {}
    current_token = token_data.get("access_token", "")
    if current_token and current_token != rejected_token:
        return current_token

    client_id = token_data.get("client_id")
    client_secret = token_data.get("client_secret")
    refresh_token = token_data.get("refresh_token")
    if not (client_id and client_secret and refresh_token):
        return ""

    if not await refresh(client_id, client_secret, refresh_token):
        return ""
    return (get_token("youtube") or {}).get("access_token", "")


async def _fetch_broadcast_id(access_token: str) -> str:
    """Find a broadcast once and cache the result to avoid repeated quota use."""
    if not access_token:
        return ""

    stored_token = (get_token("youtube") or {}).get("access_token")
    if stored_token and stored_token != access_token:
        access_token = stored_token

    cache_key = hashlib.sha256(access_token.encode("utf-8")).hexdigest()
    cached = _broadcast_discovery_cache.get(cache_key)
    if cached and time.monotonic() < cached[1]:
        logger.debug("YouTube broadcast ID discovery served from short-lived cache.")
        return cached[0]

    async with _broadcast_discovery_lock:
        cached = _broadcast_discovery_cache.get(cache_key)
        if cached and time.monotonic() < cached[1]:
            logger.debug("YouTube broadcast ID discovery served from cache after waiting.")
            return cached[0]

        quota_key = (get_token("youtube") or {}).get("client_id", "default")
        ensure_quota_available(quota_key)
        result = ""
        async with create_client(timeout=10.0) as client:
            url = "https://youtube.googleapis.com/youtube/v3/liveBroadcasts"
            headers = {"Authorization": f"Bearer {access_token}"}
            logger.debug("YouTube broadcast ID discovery: requesting broadcasts.")
            response = await client.get(
                url,
                params={"part": "id,snippet,status", "broadcastStatus": "all", "maxResults": 50},
                headers=headers,
            )
            if response.status_code == 401:
                refreshed_token = await _refresh_discovery_token(access_token)
                if refreshed_token:
                    access_token = refreshed_token
                    cache_key = hashlib.sha256(access_token.encode("utf-8")).hexdigest()
                    headers["Authorization"] = f"Bearer {access_token}"
                    response = await client.get(
                        url,
                        params={"part": "id,snippet,status", "broadcastStatus": "all", "maxResults": 50},
                        headers=headers,
                    )
                    logger.info(
                        f"YouTube broadcast ID discovery retried once after OAuth refresh; "
                        f"HTTP {response.status_code}."
                    )
                else:
                    raise RuntimeError(
                        "YouTube broadcast ID discovery returned HTTP 401 and OAuth token refresh failed."
                    )
            logger.info(f"YouTube broadcast ID discovery all query returned HTTP {response.status_code}.")
            if response.status_code != 200:
                message = quota_error(response)
                if message:
                    mark_quota_exceeded(message, quota_key)
                raise RuntimeError(
                    f"YouTube broadcast ID discovery failed with HTTP {response.status_code}: "
                    f"{redact(response.text[:1500])}"
                )

            items = response.json().get("items", [])
            live_items = [
                item for item in items
                if item.get("status", {}).get("lifeCycleStatus") in ("live", "liveStarting")
            ]
            upcoming_items = [
                item for item in items
                if item.get("status", {}).get("lifeCycleStatus") in ("upcoming", "ready")
            ]
            if live_items:
                result = live_items[0]["id"]
                logger.info("YouTube broadcast ID discovery found an active broadcast.")
            elif upcoming_items:
                public_upcoming = [
                    item for item in upcoming_items
                    if item.get("status", {}).get("privacyStatus", "public") == "public"
                ]
                if public_upcoming:
                    upcoming_items = public_upcoming
                upcoming_items.sort(
                    key=lambda item: item.get("snippet", {}).get("scheduledStartTime") or "9999"
                )
                result = upcoming_items[0]["id"]
                logger.info("YouTube broadcast ID discovery selected the nearest upcoming broadcast.")
            else:
                logger.info("No live or upcoming YouTube broadcast found.")

        _broadcast_discovery_cache[cache_key] = (result, time.monotonic() + 60)
        return result
