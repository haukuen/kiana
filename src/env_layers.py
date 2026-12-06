"""配置文件分层：NoneBot 按什么顺序读哪些 env 文件。

三层，后面的覆盖前面的（同名配置项以最后一层为准）：

1. ``.env.{ENVIRONMENT}``（默认 ``.env.prod``）：基础配置。仓库里是不含密钥的模板；
   线上 compose 把宿主机上的真实配置挂载到这个路径。
2. ``.env``：本机手写的配置与密钥，不进 git。线上镜像里没有这个文件。
3. ``data/override.env``：web_config 管理页写入的覆盖层，不进 git；线上 ``data/`` 已挂卷。

NoneBot 默认的顺序是 ``.env`` → ``.env.prod``，模板里的占位值（如 ``SUPERUSERS=[""]``）
会盖掉 ``.env`` 里的真实值，所以这里改成「模板在最底层」。进程环境变量仍然优先于所有文件。

路径一律相对项目根目录解析，不依赖启动时的工作目录。
"""

import os
from pathlib import Path

from nonebot.config import Env

PROJECT_ROOT = Path(__file__).resolve().parents[1]

OVERRIDE_ENV_VAR = "KIANA_OVERRIDE_ENV"
"""指定覆盖层文件路径的环境变量（测试用）；不设置时为 ``data/override.env``。"""


def base_env_file() -> Path:
    """基础配置文件 ``.env.{ENVIRONMENT}``；ENVIRONMENT 按 NoneBot 的规则从 ``.env`` 读取。"""
    environment = Env(_env_file=PROJECT_ROOT / ".env").environment  # pyright: ignore[reportCallIssue]
    return PROJECT_ROOT / f".env.{environment}"


def local_env_file() -> Path:
    return PROJECT_ROOT / ".env"


def override_env_file() -> Path:
    if custom := os.getenv(OVERRIDE_ENV_VAR):
        return Path(custom).expanduser().resolve()
    return PROJECT_ROOT / "data" / "override.env"


def env_files() -> tuple[Path, Path, Path]:
    """按优先级从低到高返回三层配置文件路径，直接传给 ``nonebot.init(_env_file=...)``。"""
    return base_env_file(), local_env_file(), override_env_file()


__all__ = [
    "OVERRIDE_ENV_VAR",
    "PROJECT_ROOT",
    "base_env_file",
    "env_files",
    "local_env_file",
    "override_env_file",
]
