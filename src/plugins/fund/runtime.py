"""基金插件运行时辅助模块。"""

from nonebot import get_plugin_config

from .config import Config

_cached_plugin_config: Config | None = None


def get_plugin_config_cached() -> Config:
    """获取插件配置，使用缓存避免重复获取。"""
    global _cached_plugin_config  # noqa: PLW0603
    if _cached_plugin_config is None:
        _cached_plugin_config = get_plugin_config(Config)
    return _cached_plugin_config
