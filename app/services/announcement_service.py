import re
from typing import Any
from app.utils.logger import logger
from app.utils import http_client

DEFAULT_ANNOUNCEMENT_TEMPLATE = (
    "🔴 НАЧИНАЕМ СТРИМ: {title}\n"
    "🎮 Категория: {game}\n\n"
    "Присоединяйтесь к эфиру, трансляция идет на площадках:\n"
    "{twitch_start}🟣 [Twitch]({twitch_link})\n{twitch_end}"
    "{youtube_start}🔴 [YouTube]({youtube_link})\n{youtube_end}"
    "{kick_start}🟢 [Kick]({kick_link})\n{kick_end}"
    "{livevk_start}🔵 [VK Видео Live]({livevk_link})\n{livevk_end}"
    "{goodgame_start}🟠 [GoodGame]({goodgame_link})\n{goodgame_end}"
    "{rutube_start}⚪ [RUTUBE]({rutube_link})\n{rutube_end}\n"
    "#stream #стрим #live"
)

PLATFORM_CANONICAL_KEYS = {
    "twitch": "twitch",
    "youtube": "youtube",
    "livevk": "livevk",
    "vk": "livevk",
    "vkplay": "livevk",
    "vklive": "livevk",
    "kick": "kick",
    "goodgame": "goodgame",
    "gg": "goodgame",
    "rutube": "rutube"
}

# Регулярное выражение для поиска условных блоков платформ
BLOCK_REGEX = re.compile(
    r'\{([a-zA-Z0-9_]+)_(?:text_)?start\}([\s\S]*?)\{\1_(?:text_)?end\}|'
    r'\{if_([a-zA-Z0-9_]+)\}([\s\S]*?)\{/if_\3\}|'
    r'\{([a-zA-Z0-9_]+)_block\}([\s\S]*?)\{/\5_block\}',
    re.IGNORECASE
)


class AnnouncementService:
    def __init__(self, plugin_manager, config: dict):
        self.plugin_manager = plugin_manager
        self.config = config

    def build_stream_links(self) -> dict[str, str]:
        """Собирает прямые ссылки на трансляцию ТОЛЬКО для ВКЛЮЧЕННЫХ (enabled) платформ."""
        links = {}
        platform_cfg = self.config.get("platforms", {})

        for name, plugin in self.plugin_manager.all().items():
            instance_id = name.lower()
            p_lower = instance_id.split("__", 1)[0]
            if not plugin.enabled or not platform_cfg.get(instance_id, {}).get("enabled", True):
                continue

            if p_lower == "twitch":
                slug = plugin.channel_slug
                if slug:
                    links.setdefault("twitch", f"https://twitch.tv/{slug}")
            elif p_lower == "youtube":
                bid = plugin.broadcast_id
                if bid and len(bid) == 11 and "/" not in bid:
                    links.setdefault("youtube", f"https://youtube.com/watch?v={bid}")
                else:
                    raw_ch = plugin.config.get("channel") or plugin.config.get("broadcast_id") or ""
                    if raw_ch:
                        ch_clean = raw_ch.strip().lstrip("@")
                        links.setdefault(
                            "youtube",
                            f"https://youtube.com/@{ch_clean}/live" if not raw_ch.startswith("http") else raw_ch,
                        )
            elif p_lower == "livevk":
                owner = plugin.owner_id
                if owner:
                    links.setdefault("livevk", f"https://live.vkvideo.ru/{owner}")
            elif p_lower == "kick":
                slug = plugin.channel_slug
                if slug:
                    links.setdefault("kick", f"https://kick.com/{slug}")
            elif p_lower == "goodgame":
                slug = plugin.channel_slug
                if slug:
                    links.setdefault("goodgame", f"https://goodgame.ru/{slug}")
            elif p_lower == "rutube":
                bid = plugin.broadcast_id
                if bid:
                    links.setdefault(
                        "rutube",
                        f"https://rutube.ru/video/{bid}" if len(bid) == 32 else f"https://rutube.ru/plp/{plugin.channel_id}",
                    )
                elif plugin.channel_id:
                    links.setdefault("rutube", f"https://rutube.ru/plp/{plugin.channel_id}")

        return links

    def generate_announcement_text(self, title: str = "", game: str = "", template: str = None) -> str:
        if not template:
            template = self.config.get("announcements", {}).get("template") or DEFAULT_ANNOUNCEMENT_TEMPLATE

        links_dict = self.build_stream_links()
        text = template

        # 1. Базовые переменные
        text = text.replace("{title}", title or "Прямой эфир")
        text = text.replace("{game}", game or "Разное")
        text = text.replace("{category}", game or "Разное")

        # 2. Обработка условных блоков {platform_start}...{platform_end}
        def replace_block(match):
            plat = (match.group(1) or match.group(3) or match.group(5) or "").lower()
            inner = match.group(2) or match.group(4) or match.group(6) or ""

            canonical = PLATFORM_CANONICAL_KEYS.get(plat, plat)
            if canonical in links_dict:
                url = links_dict[canonical]
                inner = inner.replace(f"{{{plat}_link}}", url)
                inner = inner.replace(f"{{{plat}_url}}", url)
                inner = inner.replace(f"{{{canonical}_link}}", url)
                inner = inner.replace(f"{{{canonical}_url}}", url)
                inner = inner.replace("{link}", url).replace("{url}", url)
                return inner
            return ""

        text = BLOCK_REGEX.sub(replace_block, text)

        # 3. Поддержка классического макроса {links}
        if "{links}" in text:
            platform_labels = {
                "twitch": "Twitch",
                "youtube": "YouTube",
                "kick": "Kick",
                "livevk": "VK Live",
                "goodgame": "GoodGame",
                "rutube": "RUTUBE"
            }
            formatted_links = "\n".join([
                f"• {platform_labels.get(p, p.capitalize())}: {url}"
                for p, url in links_dict.items()
            ]) if links_dict else "• Ссылки доступны в профиле"
            text = text.replace("{links}", formatted_links)

        # 4. Подстановка прямых одиночных тегов для активных платформ
        for p, url in links_dict.items():
            for tag in (f"{{{p}_link}}", f"{{{p}_url}}"):
                text = text.replace(tag, url)
            if p == "livevk":
                for tag in ("{vk_link}", "{vk_url}", "{vklive_link}", "{vklive_url}"):
                    text = text.replace(tag, url)
            elif p == "goodgame":
                for tag in ("{gg_link}", "{gg_url}"):
                    text = text.replace(tag, url)

        # 5. Очистка неиспользованных тегов и пустых строк
        all_possible_tags = [
            "{twitch_url}", "{twitch_link}",
            "{youtube_url}", "{youtube_link}",
            "{livevk_url}", "{livevk_link}", "{vk_url}", "{vk_link}", "{vklive_url}", "{vklive_link}",
            "{kick_url}", "{kick_link}",
            "{goodgame_url}", "{goodgame_link}", "{gg_url}", "{gg_link}",
            "{rutube_url}", "{rutube_link}"
        ]

        lines = text.split("\n")
        cleaned_lines = []
        for line in lines:
            if any(t in line for t in all_possible_tags):
                for t in all_possible_tags:
                    line = line.replace(t, "")
                # Удаляем пустые оставшиеся строчки со списками вида "• YouTube:" или "- []()"
                if re.match(
                        r'^\s*([•\-\*]\s*)?(\[[^\]]*\]\(\s*\))?\s*([A-Za-z0-9\sА-Яа-яVK\-\:\•\–\—]+[\:\–\—\-])?\s*$',
                        line):
                    continue
            cleaned_lines.append(line)

        cleaned_text = "\n".join(cleaned_lines)
        cleaned_text = re.sub(r'\n{3,}', '\n\n', cleaned_text)
        return cleaned_text.strip()

    async def send_discord_webhook(self, text: str, webhook_url: str = None) -> tuple[bool, str]:
        url = webhook_url or self.config.get("announcements", {}).get("discord_webhook_url", "").strip()
        if not url:
            return False, "Discord Webhook URL не указан в Настройках!"

        try:
            async with http_client.create_client(timeout=10.0) as client:
                payload = {"content": text}
                resp = await client.post(url, json=payload)
                if resp.status_code in (200, 204):
                    return True, "Анонс успешно отправлен в Discord!"
                return False, f"Discord Webhook вернул ошибку ({resp.status_code}): {resp.text[:150]}"
        except Exception as e:
            return False, f"Ошибка отправки в Discord: {e!r}"

    async def send_telegram_post(self, text: str, bot_token: str = None, chat_id: str = None) -> tuple[bool, str]:
        token = bot_token or self.config.get("announcements", {}).get("telegram_bot_token", "").strip()
        c_id = chat_id or self.config.get("announcements", {}).get("telegram_chat_id", "").strip()

        if not token or not c_id:
            return False, "Telegram Bot Token или Chat ID не указаны в Настройках!"

        try:
            async with http_client.create_client(timeout=10.0) as client:
                url = f"https://api.telegram.org/bot{token}/sendMessage"
                payload = {
                    "chat_id": c_id,
                    "text": text,
                    "parse_mode": "Markdown",
                    "disable_web_page_preview": False
                }
                resp = await client.post(url, json=payload)
                if resp.status_code == 200 and resp.json().get("ok"):
                    return True, "Анонс успешно отправлен в Telegram!"

                # Если сбой в парсинге Markdown — отправляем как чистый текст
                payload.pop("parse_mode", None)
                resp_retry = await client.post(url, json=payload)
                if resp_retry.status_code == 200 and resp_retry.json().get("ok"):
                    return True, "Анонс успешно отправлен в Telegram (Plain Text)!"

                return False, f"Telegram API вернул ошибку: {resp.text[:150]}"
        except Exception as e:
            return False, f"Ошибка отправки в Telegram: {e!r}"
