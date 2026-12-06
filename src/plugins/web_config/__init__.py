"""Web 配置管理页。

浏览器访问 ``/web_config``：按插件分组编辑配置，修改写入覆盖层 ``data/override.env``，
重启后生效。配置分层见 ``src/env_layers.py``，实现说明见本目录 README。

挂载：
- ``/web_config/api/*``：REST 接口（routes.py）
- ``/web_config/static/*``：前端页面与固定版本的 Vue / Element Plus（static/vendor）
"""

from pathlib import Path

import nonebot
from nonebot import get_driver, get_plugin_config, logger
from nonebot.plugin import PluginMetadata

from .config import Config

__plugin_meta__ = PluginMetadata(
    name="配置管理",
    description="Web 配置管理页：按插件编辑配置，写入覆盖层，重启生效",
    usage="浏览器访问 /web_config",
    type="application",
    config=Config,
)

_STATIC_DIR = Path(__file__).resolve().parent / "static"

_config: Config | None = None


def plugin_config() -> Config:
    global _config  # noqa: PLW0603
    if _config is None:
        _config = get_plugin_config(Config)
    return _config


def _mount() -> None:
    from fastapi import FastAPI  # noqa: PLC0415
    from fastapi.responses import RedirectResponse  # noqa: PLC0415
    from fastapi.staticfiles import StaticFiles  # noqa: PLC0415

    from . import routes  # noqa: PLC0415

    app = nonebot.get_app()
    if not isinstance(app, FastAPI):
        logger.warning("web_config 需要 ~fastapi 驱动，管理页不可用")
        return

    app.include_router(routes.public)
    app.include_router(routes.router)

    @app.get("/web_config", include_in_schema=False)
    async def _entry() -> RedirectResponse:
        return RedirectResponse(url="/web_config/static/")

    app.mount(
        "/web_config/static",
        StaticFiles(directory=_STATIC_DIR, html=True),
        name="web_config_static",
    )


driver = get_driver()
_mount()


@driver.on_startup
async def _startup() -> None:
    from . import directory, service  # noqa: PLC0415
    from .auth import auth_mode  # noqa: PLC0415

    directory.ensure_schema()
    service.take_running_snapshot()
    if auth_mode() == "disabled":
        logger.warning(
            "web_config: 监听在非回环地址且未配置 web_config_token，管理页已禁用。"
            "需要时在 .env 里设置 web_config_token"
        )
