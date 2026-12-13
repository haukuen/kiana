import sys

import nonebot
from nonebot import logger
from nonebot.adapters.qq import Adapter as QQAdapter
from nonebot.log import default_filter, default_format, logger_id

from src.env_layers import env_files
from src.storage import get_db

# 移除 NoneBot 默认的日志处理器
logger.remove(logger_id)


def _debug_only_filter(record) -> bool:
    return default_filter(record) and record["level"].no == 10


def _info_warning_filter(record) -> bool:
    return default_filter(record) and 20 <= record["level"].no < 40


def _error_and_above_filter(record) -> bool:
    return default_filter(record) and record["level"].no >= 40


# 添加新的日志处理器
# diagnose 一律关闭（loguru 默认是开的）：它会把堆栈里每个局部变量的值写进日志，
# 请求头里的 cookie、token 也会跟着落盘。
logger.add(
    sys.stdout,
    level=0,
    diagnose=False,
    format="<g>{time:MM-DD HH:mm:ss}</g> [<lvl>{level}</lvl>] <c><u>{name}</u></c> | {message}",
    filter=default_filter,
)

# 修改日志轮转配置
logger.add(
    "log/info_{time:YYYY-MM-DD}.log",
    level="INFO",
    diagnose=False,
    format=default_format,
    filter=_info_warning_filter,
    rotation="00:00",
    retention="30 days",
)
logger.add(
    "log/debug_{time:YYYY-MM-DD}.log",
    level="DEBUG",
    diagnose=False,
    format=default_format,
    filter=_debug_only_filter,
    rotation="00:00",
    retention="7 days",
)
logger.add(
    "log/error_{time:YYYY-MM-DD}.log",
    level="ERROR",
    diagnose=False,
    format=default_format,
    filter=_error_and_above_filter,
    rotation="00:00",
    retention="30 days",
)

# 配置分层 .env.prod < .env < data/override.env，见 src/env_layers.py
nonebot.init(_env_file=env_files())

driver = nonebot.get_driver()
# QQ 官方机器人适配器。NoneBot 2.5 的 load_from_toml 不读 adapters 键，需手动注册。
# 未配置 QQ_BOTS 时只注册不连接。
driver.register_adapter(QQAdapter)

nonebot.load_from_toml("pyproject.toml")


@driver.on_shutdown
async def _close_storage():
    await get_db().close()


if __name__ == "__main__":
    nonebot.run()
