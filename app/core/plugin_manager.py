import importlib
import inspect
import pkgutil
import app.platforms
from app.plugins.base import BasePlugin
from app.utils.logger import logger


class PluginManager:
    def __init__(self, config: dict, plugins_path: str = None):
        self.config = config
        self.plugins = {}

    def load_plugins(self):
        platforms_config = self.config.get("platforms", {})

        available_platforms = {
            item.name.lower(): item.name
            for item in pkgutil.iter_modules(app.platforms.__path__)
            if item.ispkg and not item.name.startswith("__")
        }

        for instance_id, platform_cfg in platforms_config.items():
            platform_key = str(instance_id).lower().split("__", 1)[0]
            platform_name = available_platforms.get(platform_key)
            if not platform_name or not isinstance(platform_cfg, dict):
                continue

            try:
                module = importlib.import_module(f"app.platforms.{platform_name}.plugin")
                for _, cls in inspect.getmembers(module, inspect.isclass):
                    if issubclass(cls, BasePlugin) and cls != BasePlugin:
                        instance = self.plugins.get(instance_id)
                        if instance is None:
                            instance = cls(config=platform_cfg)
                            instance.instance_id = instance_id
                            if platform_cfg.get("enabled", True):
                                instance.enable()
                            self.plugins[instance_id] = instance
                            logger.debug(f"Загружен плагин: {instance_id}")
                        else:
                            instance.config = platform_cfg
            except Exception as e:
                logger.error(f"Ошибка загрузки плагина {instance_id}: {e}")

    def get(self, name: str) -> BasePlugin:
        if not name:
            return None
        # Resolve an exact connection first, then retain legacy platform-name lookup.
        for k, v in self.plugins.items():
            if k.lower() == name.lower():
                return v
        if "__" in name.lower():
            return None
        for k, v in self.plugins.items():
            if k.lower().split("__", 1)[0] == name.lower():
                return v
        return None

    def all(self) -> dict:
        return self.plugins
