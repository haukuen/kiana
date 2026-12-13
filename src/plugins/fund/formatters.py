"""基金数据格式化模块"""

from typing import Any

from nonebot import logger

from .code_identifier import CodeType
from .data_fetcher import MarketQuote
from .runtime import get_plugin_config_cached


def _get_config_value(attr_name: str, default_value: Any) -> Any:
    """安全地获取配置值，如果 NoneBot 未初始化则使用默认值"""
    try:
        config = get_plugin_config_cached()
        return getattr(config, attr_name, default_value)
    except ValueError:
        # NoneBot has not been initialized
        return default_value


# 默认配置常量
DEFAULT_DISPLAY_RECENT_DAYS = 5


def _format_volume(value: float) -> str:
    """成交量/成交额用「万」「亿」显示，比一长串原始数字好读"""
    if value >= 1e8:
        return f"{value / 1e8:.2f}亿"
    if value >= 1e4:
        return f"{value / 1e4:.2f}万"
    return f"{value:.0f}"


def _signed(value: float, digits: int) -> str:
    return f"+{value:.{digits}f}" if value > 0 else f"{value:.{digits}f}"


def format_market_quote(code: str, code_type: CodeType, quote: MarketQuote) -> str:
    """格式化场内标的（个股/ETF/LOF/指数）行情文本

    Args:
        code: 用户输入的代码，原样显示
        code_type: 代码类型，决定价格精度和措辞
        quote: 行情数据

    Returns:
        格式化后的信息文本
    """
    is_index = code_type == CodeType.INDEX
    # 场内基金报价到 0.001 元，个股和指数 2 位
    digits = 3 if code_type in (CodeType.ETF, CodeType.LOF) else 2
    price_label = "最新点位" if is_index else "最新价"

    info_lines = [
        quote.name,
        f"代码: {code}",
        "",
        f"{price_label}: {quote.price:.{digits}f}",
        f"涨跌幅: {_signed(quote.change_pct, 2)}% ({_signed(quote.change, digits)})",
        f"今开: {quote.open:.{digits}f}  最高: {quote.high:.{digits}f}  最低: {quote.low:.{digits}f}",
        f"成交量: {_format_volume(quote.volume)}手",
        f"成交额: {_format_volume(quote.amount)}",
        "",
        "最近交易日涨跌:",
    ]

    display_days = _get_config_value("fund_display_recent_days", DEFAULT_DISPLAY_RECENT_DAYS)
    recent = quote.history.dropna(subset=["涨跌幅"]).tail(display_days).iloc[::-1]
    for _, row in recent.iterrows():
        info_lines.append(f"{row['日期']}: {_signed(row['涨跌幅'], 2)}% ({row['收盘']:.{digits}f})")

    return "\n".join(info_lines)


def format_fund_info(fund_code: str, fund_data: dict) -> str | None:
    """格式化基金信息文本，失败时返回 None"""
    try:
        basic_info_df = fund_data["basic_info"]
        achievement_df = fund_data["achievement"]
        nav_df = fund_data["nav"]

        # 从基本信息中获取基金名称
        fund_name_row = basic_info_df[basic_info_df["item"] == "基金名称"]
        if not fund_name_row.empty:
            fund_name = fund_name_row.iloc[0]["value"]
        else:
            fund_name = f"基金 {fund_code}"

        # 获取最近交易日的数据
        display_days = _get_config_value("fund_display_recent_days", DEFAULT_DISPLAY_RECENT_DAYS)
        recent_nav = nav_df.tail(display_days).iloc[::-1]

        # 构建信息文本
        info_lines = [
            fund_name,
            f"代码: {fund_code}",
            "",
            "最近交易日收益:",
        ]

        for _, row in recent_nav.iterrows():
            try:
                date_str = row.get("净值日期", "")
                daily_return = float(row.get("日增长率", 0))
                if daily_return > 0:
                    info_lines.append(f"{date_str}: +{daily_return:.2f}%")
                else:
                    info_lines.append(f"{date_str}: {daily_return:.2f}%")
            except (ValueError, TypeError):
                continue

        info_lines.extend(["", "阶段收益:"])

        # 添加阶段收益数据
        stage_periods = ["近1月", "近3月", "近6月", "近1年", "近3年", "近5年"]
        for period in stage_periods:
            try:
                period_data = achievement_df[achievement_df["周期"] == period]
                if not period_data.empty:
                    return_rate = float(period_data.iloc[0]["本产品区间收益"])
                    info_lines.append(f"{period}: {return_rate:.2f}%")
            except (KeyError, ValueError, IndexError) as e:
                # 如果某个周期的数据不存在或格式错误,跳过该周期
                logger.debug(f"跳过周期 {period} 的数据: {e}")
                continue

        return "\n".join(info_lines)

    except Exception as e:
        logger.opt(exception=True).error(f"格式化基金信息失败 [{fund_code}]: {e}")
        return None


def format_fund_holdings(fund_code: str, holdings_data: dict) -> str | None:
    """格式化基金十大重仓股信息，失败时返回 None"""
    try:
        holdings_df = holdings_data["holdings"]

        if holdings_df.empty:
            return f"基金 {fund_code}\n暂无持仓数据"

        # 获取最新季度的数据
        unique_quarters = holdings_df["季度"].unique()
        latest_quarter = max(unique_quarters)
        latest_holdings = holdings_df[holdings_df["季度"] == latest_quarter].head(10)

        info_lines = [
            f"十大重仓股 ({latest_quarter})",
            "",
        ]

        for idx, (_, row) in enumerate(latest_holdings.iterrows(), 1):
            try:
                stock_code = row.get("股票代码", "")
                stock_name = row.get("股票名称", "")
                ratio = float(row.get("占净值比例", 0))
                info_lines.append(f"{idx}. {stock_name}({stock_code}) {ratio:.2f}%")
            except (ValueError, TypeError):
                continue

        return "\n".join(info_lines)

    except Exception as e:
        logger.opt(exception=True).error(f"格式化基金持仓信息失败 [{fund_code}]: {e}")
        return None
