import urllib.parse
from app.utils import http_client
from app.utils.config import save_config
from app.utils.logger import logger


class GameService:
    def __init__(self, config: dict, plugin_manager):
        self.config = config if isinstance(config, dict) else {}
        self.plugin_manager = plugin_manager
        fav_cfg = self.config.get("favorites")
        self.favorites = fav_cfg.get("games", []) if isinstance(fav_cfg, dict) else []

    def get_favorites(self) -> list:
        return self.favorites

    def add_favorite(self, game_name: str) -> bool:
        if game_name and game_name not in self.favorites:
            self.favorites.append(game_name)
            if "favorites" not in self.config or not isinstance(self.config.get("favorites"), dict):
                self.config["favorites"] = {}
            self.config["favorites"]["games"] = self.favorites
            save_config(self.config)
            return True
        return False

    async def search_games(self, query: str) -> list:
        """Поиск игр через API Twitch с безопасным экранированием спецсимволов."""
        if not query or not query.strip():
            return self.favorites

        clean_query = query.strip()
        twitch_plugin = self.plugin_manager.get("twitch")

        if twitch_plugin and twitch_plugin.enabled and twitch_plugin.token:
            try:
                # Экранируем запрос для защиты от невалидных URL
                encoded_query = urllib.parse.quote(clean_query)
                url = f"https://api.twitch.tv/helix/search/categories?query={encoded_query}"

                # headers живут в api_client (у TwitchPlugin их нет -> раньше всегда AttributeError),
                # токен нужно освежить заранее, а запрос пустить через http_client (прокси)
                await twitch_plugin._ensure_token_valid()
                async with http_client.create_client(timeout=5.0) as client:
                    resp = await client.get(url, headers=twitch_plugin.api_client.headers)
                    if resp.status_code == 200:
                        data = resp.json()
                        return [item["name"] for item in data.get("data", [])]
            except Exception as e:
                logger.error(f"GameService: Ошибка поиска игр через Twitch API: {e!r}")

        # Резервный поиск по локальному избранному
        return [g for g in self.favorites if clean_query.lower() in g.lower()]
