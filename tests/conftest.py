import os
import tempfile
from pathlib import Path

import pytest
import pytest_asyncio
from nonebug import NONEBOT_INIT_KWARGS

TEST_DB_PATH = Path(tempfile.gettempdir()) / "kiana-pytest.sqlite3"


def pytest_configure(config: pytest.Config) -> None:
    """配置 NoneBot 初始化参数"""
    os.environ["KIANA_DB_PATH"] = str(TEST_DB_PATH)
    for suffix in ("", "-shm", "-wal"):
        Path(f"{TEST_DB_PATH}{suffix}").unlink(missing_ok=True)

    # 只读 .env.prod 模板，不读真实 .env：避免测试进程拿到带真实 secret 的 QQ_BOTS，
    # 也避免适配器因为「配置了 websocket bot」而要求驱动支持 websocket 客户端。
    # 与线上一致，测试驱动同样带上 ~httpx + ~websockets（QQ 适配器的硬性要求）。
    config.stash[NONEBOT_INIT_KWARGS] = {
        "driver": "~fastapi+~httpx+~websockets",
        "_env_file": [str(Path(__file__).resolve().parent.parent / ".env.prod")],
    }

    config.addinivalue_line(
        "markers",
        "live_ai: 真实调用 AI API 的集成测试(默认 skip,需 -m live_ai 显式启用)",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """默认不收集 live_ai 测试,除非 -m live_ai 显式启用。

    `-m` 选项未指定或不是恰好 "live_ai" 时,所有 live_ai 标记的用例都被 skip。
    这样常规 `pytest` 不会触发真实 AI 调用,且不影响其他 marker 表达式
    (例如 `pytest -m "not slow"` 时 live_ai 也会被 skip)。
    """
    mark_expr = config.getoption("-m") or ""
    if mark_expr.strip() != "live_ai":
        skip_live = pytest.mark.skip(
            reason="live_ai 测试默认 skip,用 -m live_ai 显式启用",
        )
        for item in items:
            if "live_ai" in item.keywords:
                item.add_marker(skip_live)


@pytest.fixture(scope="session", autouse=True)
async def load_plugins(_nonebot_init: None):
    """在 NoneBot 初始化后自动加载插件"""
    from nonebot import get_driver, load_plugin
    from nonebot.adapters.qq import Adapter as QQAdapter

    get_driver().register_adapter(QQAdapter)

    # 先加载前置插件，供协议测试和消费者使用。
    load_plugin("src.plugins.ai_provider")
    load_plugin("src.plugins.fund")
    load_plugin("src.plugins.gold")
    load_plugin("src.plugins.qqq")
    load_plugin("src.plugins.doubili")
    load_plugin("src.plugins.un_nickname")
    # web_config 的测试要看到所有插件的配置。必须在任何用例直接 import 插件模块之前加载：
    # 模块先被当普通模块导入后，load_plugin 就不会再把它登记成插件。
    load_plugin("src.plugins.anime_trace")
    load_plugin("src.plugins.gotify")
    load_plugin("src.plugins.web_config")

    from src.plugins.un_nickname.db import ensure_schema as ensure_un_nickname_schema

    ensure_un_nickname_schema()


DEFAULT_AI_BASE_URL = "https://example.com/v1"
DEFAULT_AI_API_KEY = "sk-test"
DEFAULT_AI_MODEL = "gpt-test"
DEFAULT_AI_PROVIDER_ID = "fake"


@pytest.fixture(autouse=True)
def reset_ai_endpoint() -> None:
    """每个用例前把 ai_provider 的供应商档案设回测试默认值。

    共享层及其消费者使用同一套测试档案；
    需要「未配置」场景的用例自行改 ``config`` 即可，下一个用例会由本 fixture 复原。
    """
    from src.plugins.ai_provider.config import config as ai_config
    from src.plugins.ai_provider.service import reset_auto_cache

    ai_config.ai_providers = [
        {
            "id": DEFAULT_AI_PROVIDER_ID,
            "protocol": "openai_chat",
            "base_url": DEFAULT_AI_BASE_URL,
            "api_key": DEFAULT_AI_API_KEY,
            "models": [],
        }
    ]
    ai_config.ai_default_model = f"{DEFAULT_AI_PROVIDER_ID}/{DEFAULT_AI_MODEL}"
    ai_config.ai_plugin_models = {}
    reset_auto_cache()


@pytest_asyncio.fixture(autouse=True)
async def reset_nickname_tables() -> None:
    """每个用例前清空昵称插件的表和缓存。"""
    from src.plugins.un_nickname.cache import _collection_cache, _nickname_cache
    from src.plugins.un_nickname.db import ensure_schema as ensure_un_nickname_schema
    from src.storage import get_db

    ensure_un_nickname_schema()
    _nickname_cache.clear()
    _collection_cache.clear()
    await get_db().execute("DELETE FROM nicknames")
    await get_db().execute("DELETE FROM nickname_collections")


@pytest.fixture(autouse=True)
def reset_qqq_cooldown() -> None:
    """每个用例前重置 QQQ 插件的冷却状态。"""
    from src.plugins.qqq import cooldown_manager

    cooldown_manager._last_call.clear()


@pytest_asyncio.fixture
async def fund_plugin():
    """获取 fund 插件实例"""
    from nonebot import get_plugin

    plugin = get_plugin("fund")
    if plugin is None:
        pytest.skip("fund 插件未加载")

    return plugin
