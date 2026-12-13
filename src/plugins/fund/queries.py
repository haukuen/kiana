"""基金查询协调模块"""

from nonebot import logger

from .code_identifier import CodeType
from .data_fetcher import get_fund_data, get_fund_holdings, get_market_quote
from .formatters import (
    DEFAULT_DISPLAY_RECENT_DAYS,
    format_fund_holdings,
    format_fund_info,
    format_market_quote,
)
from .runtime import get_plugin_config_cached


def _get_config_value[T](attr_name: str, default_value: T) -> T:
    """安全地获取配置值，如果 NoneBot 未初始化则使用默认值"""
    try:
        config = get_plugin_config_cached()
        return getattr(config, attr_name, default_value)
    except ValueError:
        # NoneBot has not been initialized
        return default_value


async def _query_off_market_fund(code: str) -> tuple[str | None, str | None]:
    """查询场外基金数据

    Args:
        code: 基金代码

    Returns:
        (info_text, holdings_text) 元组
    """
    if not _get_config_value("fund_enable_off_market", True):
        logger.debug(f"场外基金查询已禁用: {code}")
        return None, None

    fund_data = await get_fund_data(code)
    if not fund_data["success"]:
        logger.info(f"场外基金数据获取失败: {code}")
        return None, None

    info_text = format_fund_info(code, fund_data)

    # 获取持仓数据。默认关闭：带上十大重仓股回复太长，关闭时连请求都不发。
    # 关闭时由按钮按需调用 query_fund_holdings。
    if info_text is None or not _get_config_value("fund_enable_holdings", False):
        return info_text, None

    return info_text, await query_fund_holdings(code)


async def query_fund_holdings(code: str) -> str | None:
    """查询并格式化场外基金的十大重仓股

    Args:
        code: 场外基金代码

    Returns:
        格式化后的持仓文本，获取失败时返回 None
    """
    holdings_data = await get_fund_holdings(code)
    if not holdings_data["success"]:
        logger.info(f"获取基金持仓数据失败: {holdings_data.get('error', '未知错误')}")
        return None
    return format_fund_holdings(code, holdings_data)


# 场内各类型对应的功能开关
_MARKET_SWITCHES: dict[CodeType, str] = {
    CodeType.ETF: "fund_enable_etf",
    CodeType.LOF: "fund_enable_lof",
    CodeType.STOCK: "fund_enable_stocks",
    CodeType.INDEX: "fund_enable_index",
}

# 多取几天：第一行没有前收盘算不出涨跌幅，停牌日也会占位
_HISTORY_PADDING_DAYS = 5


async def _query_market(code: str, code_type: CodeType) -> tuple[str | None, str | None]:
    """查询场内标的（个股/ETF/LOF/指数）

    Args:
        code: 代码
        code_type: 代码类型

    Returns:
        (info_text, None) 元组
    """
    if not _get_config_value(_MARKET_SWITCHES[code_type], True):
        logger.debug(f"{code_type.value} 查询已禁用: {code}")
        return None, None

    display_days = _get_config_value("fund_display_recent_days", DEFAULT_DISPLAY_RECENT_DAYS)
    quote = await get_market_quote(code, display_days + _HISTORY_PADDING_DAYS)
    if quote is None:
        return None, None

    return format_market_quote(code, code_type, quote), None


async def query_by_code_type(code: str, code_type: CodeType) -> tuple[str | None, str | None]:
    """根据代码类型查询数据并格式化

    Args:
        code: 代码字符串
        code_type: 代码类型

    Returns:
        (info_text, holdings_text) 元组，失败时返回 (None, None)
    """
    try:
        if code_type == CodeType.OFF_MARKET_FUND:
            return await _query_off_market_fund(code)
        if code_type in _MARKET_SWITCHES:
            return await _query_market(code, code_type)
        return None, None

    except Exception as e:
        logger.opt(exception=True).error(f"查询{code_type.value}数据时发生错误 [{code}]: {e}")
        return None, None
