"""美股行情查询插件（基于 yfinance / 雅虎财经接口）"""

import asyncio
import re
import time
from dataclasses import dataclass

import yfinance as yf
from nonebot import get_plugin_config, logger, on_fullmatch, on_regex
from nonebot.adapters.onebot.v11 import GroupMessageEvent, MessageEvent
from nonebot.plugin import PluginMetadata

from ..group_permission import create_sub_feature_rule
from .config import Config

__plugin_meta__ = PluginMetadata(
    name="us_stock",
    description="美股行情查询（个股/ETF/指数，基于雅虎财经）",
    usage=(
        "发送 qqq 查询纳斯达克100ETF\n"
        "发送 $代码 查询美股行情，如 $AAPL、$QQQ、$BRK.B\n"
        "支持一次查多个：$AAPL $TSLA $NVDA\n"
        "指数别名：$SPX(标普500) $DJI(道琼斯) $IXIC(纳斯达克)"
    ),
    config=Config,
)

REQUEST_TIMEOUT_SECONDS = 10.0
MAX_TICKERS_PER_QUERY = 8

# 用户输入别名 -> Yahoo 符号（指数没法直接输入 ^ 开头的官方符号）
TICKER_ALIASES = {
    "SPX": "^GSPC",
    "GSPC": "^GSPC",
    "DJI": "^DJI",
    "IXIC": "^IXIC",
    "VIX": "^VIX",
    "NDX": "^NDX",
}

config: Config = get_plugin_config(Config)

is_us_stock_query_enabled = create_sub_feature_rule(
    config_getter=lambda: config,
    plugin_enabled_attr="us_stock_plugin_enabled",
    feature_enabled_attr="us_stock_enable_price_query",
    prefix="us_stock_",
)

# $AAPL、$BRK.B，可空格分隔多个；整体匹配避免误触（$100、聊天中夹带 $ 不触发）
us_stock = on_regex(
    r"^(?:\$[A-Za-z]{1,5}(?:\.[A-Za-z])?)(?:\s+\$[A-Za-z]{1,5}(?:\.[A-Za-z])?)*$",
    rule=is_us_stock_query_enabled,
    priority=5,
    block=True,
)
# 保留旧触发词 qqq（插件前身只查 QQQ）
qqq = on_fullmatch("qqq", rule=is_us_stock_query_enabled, ignorecase=True, priority=5, block=True)

TICKER_INPUT_PATTERN = re.compile(r"\$([A-Za-z]{1,5}(?:\.[A-Za-z])?)")


@dataclass
class StockQuote:
    """单只美股行情"""

    symbol: str
    name: str
    price: float
    change: float
    percent: float
    currency: str

    def format_message(self) -> str:
        pct_sign = "+" if self.percent >= 0 else ""
        return f"{self.symbol} {self.price:.2f}（{pct_sign}{self.percent:.2f}%）"


@dataclass
class QueryResult:
    """一次查询的聚合结果"""

    quotes: list[StockQuote]
    failed_symbols: list[str]

    def format_message(self) -> str:
        lines = [quote.format_message() for quote in self.quotes]
        if self.failed_symbols:
            lines.append(f"未找到: {', '.join(self.failed_symbols)}")
        return "\n".join(lines)


class CooldownManager:
    """群聊查询冷却"""

    def __init__(self) -> None:
        self._last_call: dict[int, float] = {}

    def remaining(self, group_id: int, cooldown_time: int) -> int:
        last_call = self._last_call.get(group_id, 0)
        return max(0, int(last_call + cooldown_time - time.time()))

    def update(self, group_id: int) -> None:
        self._last_call[group_id] = time.time()


cooldown_manager = CooldownManager()


def normalize_ticker(raw: str) -> str:
    """把用户输入的代码归一化为 Yahoo 符号

    - 大写化
    - 点分后缀转连字符（BRK.B -> BRK-B，雅虎的规范写法）
    - 应用指数别名表（SPX -> ^GSPC）
    """
    symbol = raw.upper().replace(".", "-")
    return TICKER_ALIASES.get(symbol, symbol)


def extract_tickers(text: str) -> list[str]:
    """从消息文本中提取并归一化 ticker 列表（保序去重）"""
    seen: set[str] = set()
    tickers: list[str] = []
    for match in TICKER_INPUT_PATTERN.finditer(text):
        symbol = normalize_ticker(match.group(1))
        if symbol not in seen:
            seen.add(symbol)
            tickers.append(symbol)
    return tickers


def _extract_quote(symbol: str, fast_info) -> StockQuote | None:
    """从 yfinance fast_info 构造行情对象，数据缺失时返回 None"""
    try:
        price = fast_info.last_price
        previous_close = fast_info.previous_close
        if price is None or previous_close in (None, 0):
            return None
        change = price - previous_close
        percent = change / previous_close * 100
        currency = fast_info.currency or "USD"
        return StockQuote(
            symbol=symbol,
            name=symbol,
            price=float(price),
            change=float(change),
            percent=float(percent),
            currency=str(currency),
        )
    except Exception as e:
        logger.debug(f"[美股] fast_info 数据不完整 [{symbol}]: {e}")
        return None


async def fetch_quotes(symbols: list[str]) -> QueryResult:
    """批量获取美股行情

    单个符号并发获取，失效符号汇总到 failed_symbols 不影响其他符号。
    """
    if not symbols:
        return QueryResult(quotes=[], failed_symbols=[])

    async def fetch_one(symbol: str) -> tuple[str, StockQuote | None]:
        try:
            ticker = await asyncio.wait_for(
                asyncio.to_thread(lambda: yf.Ticker(symbol).fast_info),
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
            return symbol, _extract_quote(symbol, ticker)
        except TimeoutError:
            logger.warning(f"[美股] 获取超时 [{symbol}]")
            return symbol, None
        except Exception as e:
            logger.warning(f"[美股] 获取失败 [{symbol}]: {e}")
            return symbol, None

    pairs = await asyncio.gather(*(fetch_one(symbol) for symbol in symbols))
    quotes = [quote for _, quote in pairs if quote is not None]
    failed = [symbol for symbol, quote in pairs if quote is None]
    return QueryResult(quotes=quotes, failed_symbols=failed)


async def _reply_with_cooldown(matcher, event: MessageEvent, symbols: list[str]) -> None:
    """带冷却的查询回复（群聊冷却/私聊不限）"""
    if isinstance(event, GroupMessageEvent):
        remaining_time = cooldown_manager.remaining(event.group_id, config.us_stock_cooldown_time)
        if remaining_time > 0:
            await matcher.finish(f"冷却中，请等待 {remaining_time} 秒后再试")

    limited = symbols[:MAX_TICKERS_PER_QUERY]
    dropped = len(symbols) - len(limited)
    if dropped > 0:
        await matcher.send(f"单次最多查询 {MAX_TICKERS_PER_QUERY} 个，已忽略后 {dropped} 个")

    result = await fetch_quotes(limited)
    if not result.quotes:
        await matcher.finish("获取行情失败，请稍后重试")

    suffix = f"\n（已忽略 {dropped} 个）" if dropped > 0 else ""
    await matcher.finish(result.format_message() + suffix)


@us_stock.handle()
async def handle_us_stock_query(event: MessageEvent) -> None:
    """处理 $TICKER 查询（支持批量）"""
    await _reply_with_cooldown(us_stock, event, extract_tickers(str(event.message)))


@qqq.handle()
async def handle_qqq_query(event: MessageEvent) -> None:
    """处理 qqq 查询（固定查 QQQ）"""
    await _reply_with_cooldown(qqq, event, ["QQQ"])
