"""基金数据获取模块

数据源（2026-12 直连实测后选定，不好用的已剔除）：

- 场内（个股、ETF、LOF、指数）：腾讯 ``newfqkline`` 日 K。一次请求同时返回日线和
  实时快照（名称、现价、涨跌、成交量额），沪深北三市、ETF/LOF/指数都覆盖，约 0.13s。
  东方财富 ``push2`` / ``push2his`` 直连也会被断开（TLS 握手后 EOF），已不再使用；
  ``web.ifzq.gtimg.cn`` 的老接口对北交所只回 1 天，所以用 ``proxy.finance.qq.com`` 这个。
- 场外基金：雪球（基本信息、阶段收益）+ 东方财富基金站（净值、持仓），经 akshare。
  这几个不在 ``push2`` 域名上，直连稳定。

都是国内接口，一律直连：开发机常配境外代理（``HTTPS_PROXY``），绕到境外反而连不上或变慢。
腾讯请求用 ``trust_env=False``；akshare 内部用 requests，只能靠 ``NO_PROXY`` 把域名排除掉。

akshare 是同步库，放在专用线程池里跑并限时等待，见 :func:`_call_akshare`。
"""

import asyncio
import functools
import os
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import akshare as ak
import httpx
import pandas as pd
from nonebot import logger

from .market_rules import infer_stock_market

TENCENT_KLINE_URL = "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get"
REQUEST_TIMEOUT = 8.0

AKSHARE_TIMEOUT = 10.0
"""单次 akshare 调用最多等多久（秒）；正常耗时不到 1 秒。"""

# 不用 asyncio.to_thread 的默认线程池：东方财富的两个接口（净值、持仓）在 akshare 里
# 发请求不带超时，也没有参数可传，连接挂住时线程收不回来。挂在专用池里最多拖慢场外基金
# 查询；挂在默认池里会占掉全进程共用的线程，其他功能跟着卡住。
_akshare_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="kiana-akshare")

# 科创板：腾讯的成交量单位是「股」，其余板块是「手」
_STAR_MARKET_PREFIXES = ("sh688", "sh689")

# akshare 场外基金用到的域名（requests 按后缀匹配 NO_PROXY）
_DIRECT_DOMAINS = ("eastmoney.com", "danjuanfunds.com")


def _bypass_proxy_for_domestic_sites() -> None:
    """把 akshare 用到的国内域名加进 NO_PROXY，让 requests 直连

    akshare 不接受 session / proxies 参数，只能改环境变量。只追加、不覆盖用户已有的值。
    """
    for key in ("NO_PROXY", "no_proxy"):
        current = [x for x in os.environ.get(key, "").split(",") if x]
        missing = [d for d in _DIRECT_DOMAINS if d not in current]
        if missing:
            os.environ[key] = ",".join([*current, *missing])


_bypass_proxy_for_domestic_sites()


@dataclass
class MarketQuote:
    """场内标的（个股/ETF/LOF/指数）的行情

    ``history`` 列为 日期、开盘、收盘、最高、最低、成交量（手），按日期升序，
    另附 涨跌幅（%，第一行无前收盘为 NaN）。
    """

    name: str
    price: float
    prev_close: float
    open: float
    high: float
    low: float
    change: float
    change_pct: float
    volume: float
    """成交量，手（已按 成交额 ÷ 成交量 ÷ 价格 核对各板块口径，科创板已换算）"""
    amount: float
    """成交额，元"""
    history: pd.DataFrame
    quote_time: datetime | None = None
    """报价时间（qt[30]，北京时间）。休市时停在最后一个交易时点；解析不了为 None"""


def to_tencent_symbol(code: str) -> str:
    """把 ``002240.SZ`` / ``510300`` 这类代码转成腾讯的 ``sz002240`` / ``sh510300``

    不带后缀的按号段推断：5 开头沪市基金，1 开头深市基金，399 深证指数，其余按股票规则。
    """
    pure, _, exchange = code.strip().upper().partition(".")
    if exchange:
        return f"{exchange.lower()}{pure}"
    if pure.startswith("5"):
        return f"sh{pure}"
    if pure.startswith(("1", "399")):
        return f"sz{pure}"
    return f"{infer_stock_market(pure)}{pure}"


def _parse_tencent_kline(symbol: str, payload: dict) -> MarketQuote | None:
    """解析腾讯 newfqkline 返回；代码不存在或字段缺失时返回 None"""
    data = (payload.get("data") or {}).get(symbol) or {}
    qt = (data.get("qt") or {}).get(symbol) or []
    rows = data.get("qfqday") or data.get("day") or []
    if len(qt) < 38 or not rows:
        return None

    history = pd.DataFrame(
        [r[:6] for r in rows], columns=["日期", "开盘", "收盘", "最高", "最低", "成交量"]
    )
    for col in ("开盘", "收盘", "最高", "最低", "成交量"):
        history[col] = pd.to_numeric(history[col])
    history["涨跌幅"] = history["收盘"].pct_change() * 100

    # qt 字段位置：1 名称 3 现价 4 昨收 5 今开 6 成交量 30 报价时间 31 涨跌 32 涨跌幅 33 最高 34 最低 37 成交额(万)
    # 腾讯的成交量其余板块都是「手」，唯独科创板（688/689）是「股」，统一换算成手
    volume = float(qt[6])
    if symbol.startswith(_STAR_MARKET_PREFIXES):
        volume /= 100
        history["成交量"] /= 100
    return MarketQuote(
        name=qt[1],
        price=float(qt[3]),
        prev_close=float(qt[4]),
        open=float(qt[5]),
        high=float(qt[33]),
        low=float(qt[34]),
        change=float(qt[31]),
        change_pct=float(qt[32]),
        volume=volume,
        amount=float(qt[37]) * 10000,
        history=history,
        quote_time=_parse_quote_time(qt[30]),
    )


def _parse_quote_time(raw: object) -> datetime | None:
    """解析 qt[30] 报价时间，形如 ``20261222161427``；格式不对返回 None"""
    try:
        return datetime.strptime(str(raw), "%Y%m%d%H%M%S")
    except ValueError:
        return None


async def get_market_quote(code: str, days: int) -> MarketQuote | None:
    """获取场内标的行情（个股、ETF、LOF、指数通用）

    Args:
        code: 代码，如 ``002240.SZ``、``510300``、``000001.SH``
        days: 取最近多少个交易日的日线

    Returns:
        行情数据，代码不存在或请求失败时返回 None
    """
    symbol = to_tencent_symbol(code)
    # 个股、ETF 要前复权（qfqday），指数和 LOF 没有复权口径，同样的参数会返回 day
    params = {"param": f"{symbol},day,,,{days},qfq"}
    try:
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT, trust_env=False) as client:
            response = await client.get(TENCENT_KLINE_URL, params=params)
            response.raise_for_status()
            quote = _parse_tencent_kline(symbol, response.json())
    except (httpx.HTTPError, ValueError) as e:
        logger.warning(f"腾讯行情请求失败 [{code}]: {e}")
        return None

    if quote is None:
        logger.info(f"腾讯行情无数据 [{code}]")
    return quote


async def _call_akshare[T](func: Callable[..., T], **kwargs: Any) -> T:
    """在专用线程池里调用 akshare 的同步函数，最多等 ``AKSHARE_TIMEOUT`` 秒

    Args:
        func: akshare 函数
        **kwargs: 传给它的参数

    Returns:
        函数返回值

    Raises:
        TimeoutError: 超时。还在排队的调用会被撤销；已经在跑的线程停不下来，
            只是不再等它
    """
    loop = asyncio.get_running_loop()
    future = loop.run_in_executor(_akshare_executor, functools.partial(func, **kwargs))
    return await asyncio.wait_for(future, timeout=AKSHARE_TIMEOUT)


async def get_fund_data(fund_code: str) -> dict:
    """获取基金数据,包括基本信息、业绩和净值信息"""
    try:
        # 获取基金基本信息。雪球的两个接口支持 timeout，传进去线程才会真的按时返回
        basic_info_df = await _call_akshare(
            ak.fund_individual_basic_info_xq, symbol=fund_code, timeout=AKSHARE_TIMEOUT
        )

        if basic_info_df.empty or len(basic_info_df) == 0:
            logger.debug(f"未找到场外基金 {fund_code} 的基本信息")
            return {"success": False, "error": "未找到基金信息"}

        # 获取基金业绩数据
        achievement_df = await _call_akshare(
            ak.fund_individual_achievement_xq, symbol=fund_code, timeout=AKSHARE_TIMEOUT
        )

        # 获取基金净值数据
        nav_df = await _call_akshare(
            ak.fund_open_fund_info_em, symbol=fund_code, indicator="单位净值走势"
        )

        # 检查净值数据是否有效
        if nav_df.empty or len(nav_df) == 0:
            logger.debug(f"基金 {fund_code} 净值数据为空")
            return {"success": False, "error": "净值数据不可用"}

        return {
            "basic_info": basic_info_df,
            "achievement": achievement_df,
            "nav": nav_df,
            "success": True,
        }
    except TimeoutError:
        logger.warning(f"获取场外基金数据超时 [{fund_code}]（{AKSHARE_TIMEOUT:g}s）")
        return {"success": False, "error": "请求超时"}
    except Exception as e:
        logger.opt(exception=True).error(f"获取场外基金数据失败 [{fund_code}]: {e}")
        return {"success": False, "error": str(e)}


async def get_fund_holdings(fund_code: str) -> dict:
    """获取基金十大重仓股信息"""
    try:
        current_year = datetime.now().year
        holdings_df = pd.DataFrame()

        # 年初时最新披露季度通常仍属于上一年，当前年份为空时回退到上一年。
        for year in (current_year, current_year - 1):
            holdings_df = await _call_akshare(
                ak.fund_portfolio_hold_em, symbol=fund_code, date=str(year)
            )
            if not holdings_df.empty:
                if year != current_year:
                    logger.info(f"基金 {fund_code} 持仓数据回退到 {year} 年")
                break

        return {
            "holdings": holdings_df,
            "success": True,
        }
    except TimeoutError:
        logger.warning(f"获取基金持仓数据超时 [{fund_code}]（{AKSHARE_TIMEOUT:g}s）")
        return {"success": False, "error": "请求超时"}
    except Exception as e:
        logger.opt(exception=True).error(f"获取基金持仓数据失败 [{fund_code}]: {e}")
        return {"success": False, "error": str(e)}
