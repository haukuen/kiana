"""美股行情查询插件：qqq 快捷查询纳斯达克 100 ETF，$代码 查询任意美股"""

import re
import time
from dataclasses import dataclass

import httpx
from nonebot import get_plugin_config, logger, on_message
from nonebot.adapters.qq import QQMessageEvent
from nonebot.params import RegexGroup
from nonebot.plugin import PluginMetadata
from nonebot.rule import Rule

from ..group_permission import create_sub_feature_rule
from ..qq_helpers import fullmatch_rule, get_group_id, regex_rule
from .config import Config

__plugin_meta__ = PluginMetadata(
    name="qqq",
    description="美股行情查询（含盘前盘后）",
    usage=(
        "qqq - 查询纳斯达克100ETF\n"
        "$代码 - 查询美股个股、ETF、指数，如 $AAPL、$BRK.B、$NDX（纳斯达克100）、$SPX（标普500）"
    ),
    config=Config,
)

# 用分时接口而不是 qt.gtimg.cn/q=usQQQ：后者只有常规时段（美东 9:30-16:00），
# 盘前盘后一直停在收盘价；分时接口的 pandata 带盘前/盘后最新价。
# 个股、ETF、指数都能查；交易所后缀可省略（usAAPL 与 usAAPL.OQ 等价），但代码必须大写。
TENCENT_MINUTE_URL = "https://web.ifzq.gtimg.cn/appstock/app/UsMinute/query"
REQUEST_TIMEOUT = 5.0

# $ 后面跟字母开头的代码；限定字母开头，避免「$100」这类金额误触发。允许 . - / 写股票类别（BRK.B）。
# ＄ 是中文输入法下的全角美元符。
_TICKER_PATTERN = r"^[$＄]\s*([A-Za-z][A-Za-z./-]{0,9})$"

# 常用但腾讯不认的写法 → 腾讯代码（DJI / NDX / IXIC / INX 腾讯本身就认）
_TICKER_ALIASES = {"SPX": "INX"}

# pandata.tag → 显示名。"after" 已于 2026-12-11 盘后实测。
# TODO: 盘前的 "pre" 是推测，还没实测。工作日美东盘前（北京时间冬令时 17:00-22:30，
#  夏令时 16:00-21:30）请求一次 UsMinute，确认 pandata.tag 的实际取值和 time 是否为美东时间；
#  不对就改这里。tag 对不上时盘前价格不显示，日志会记「美股未知的盘外时段标记」。
_SESSION_LABELS = {"pre": "盘前", "after": "盘后"}

config: Config = get_plugin_config(Config)

is_qqq_query_enabled = create_sub_feature_rule(
    config_getter=lambda: config,
    plugin_enabled_attr="qqq_plugin_enabled",
    feature_enabled_attr="qqq_enable_price_query",
    prefix="qqq_",
)

is_ticker_query_enabled = create_sub_feature_rule(
    config_getter=lambda: config,
    plugin_enabled_attr="qqq_plugin_enabled",
    feature_enabled_attr="qqq_enable_ticker_query",
    prefix="qqq_",
)

# 不用 on_fullmatch：@机器人 放在末尾时纯文本是 "qqq "，FullmatchRule 不 strip 会失配。
qqq = on_message(
    rule=Rule(is_qqq_query_enabled, fullmatch_rule("qqq", ignorecase=True)),
    priority=5,
    block=True,
)

us_stock = on_message(
    rule=Rule(is_ticker_query_enabled, regex_rule(_TICKER_PATTERN)),
    priority=5,
    block=True,
)


class QuoteFetchError(Exception):
    """请求或解析腾讯行情失败（区别于代码不存在）"""


@dataclass
class UsQuote:
    """美股行情数据"""

    name: str
    price: float
    change: float
    percent: float
    open: float
    high: float
    low: float
    prev_close: float
    ext_label: str | None = None
    """盘前/盘后，没有盘外行情时为 None"""
    ext_price: float = 0.0
    ext_percent: float = 0.0
    """相对常规时段收盘价的涨跌幅"""

    def format_message(self) -> str:
        """一行：现价（涨跌幅），有盘外行情时后接 盘前/盘后 价格（涨跌幅）"""
        message = f"{_format_price(self.price)}（{_signed_pct(self.percent)}）"
        if self.ext_label:
            ext = f"{_format_price(self.ext_price)}（{_signed_pct(self.ext_percent)}）"
            message += f" {self.ext_label} {ext}"
        return message

    def format_with_name(self, ticker: str) -> str:
        """$代码 查询用：第一行名称和代码，第二行同 :meth:`format_message`"""
        return f"{self.name} {ticker}\n{self.format_message()}"


def _format_price(value: float) -> str:
    """不足 1 美元的低价股保留 4 位小数，否则 2 位"""
    return f"{value:.2f}" if value >= 1 else f"{value:.4f}"


def _signed_pct(value: float) -> str:
    return f"{'+' if value >= 0 else ''}{value:.2f}%"


def normalize_ticker(raw: str) -> str:
    """把用户输入的代码转成腾讯代码（不含 ``us`` 前缀）

    腾讯只认大写；股票类别写法 ``BRK-B`` / ``BRK/B`` 统一成 ``BRK.B``；再套别名。
    """
    ticker = re.sub(r"[-/]", ".", raw.strip().upper())
    return _TICKER_ALIASES.get(ticker, ticker)


class CooldownManager:
    """群聊查询冷却"""

    def __init__(self) -> None:
        # 键是「群 openid:代码」：同一群查不同代码互不影响，只拦同一代码的重复查询
        self._last_call: dict[str, float] = {}

    def remaining(self, key: str, cooldown_time: int) -> int:
        last_call = self._last_call.get(key, 0)
        return max(0, int(last_call + cooldown_time - time.time()))

    def update(self, key: str) -> None:
        self._last_call[key] = time.time()


cooldown_manager = CooldownManager()


def _parse_extended(pandata: object, regular_time: str) -> tuple[str, float, float] | None:
    """解析盘前/盘后行情，返回 (显示名, 价格, 涨跌幅)

    只有比常规时段报价更新的才算数：常规时段开盘后 pandata 可能还留着上一时段的数据。
    两个时间都是美东时间 ``YYYY-MM-DD HH:MM:SS``，可以直接按字符串比较。
    """
    if not isinstance(pandata, dict):
        return None
    label = _SESSION_LABELS.get(pandata.get("tag", ""))
    if label is None:
        if pandata.get("tag"):
            logger.info(f"美股未知的盘外时段标记: {pandata}")
        return None
    if str(pandata.get("time", "")) <= regular_time:
        return None
    try:
        price = float(pandata["last"])
        percent = float(pandata["pct"])
    except (KeyError, TypeError, ValueError):
        return None
    if price <= 0:
        return None
    return label, price, percent


def _parse_tencent_minute(payload: dict, symbol: str) -> tuple[UsQuote, str, bool] | None:
    """解析腾讯分时接口返回

    ``qt`` 与 qt.gtimg.cn 的字段位置相同：1 名称 2 完整代码 3 现价 4 昨收 5 今开
    30 时间 31 涨跌 32 涨跌幅 33 最高 34 最低。

    Args:
        payload: 接口返回的 JSON
        symbol: 请求时的代码，如 ``usAAPL``；返回体按原样回显它作为键

    Returns:
        (行情, 带交易所后缀的完整代码如 ``BRK.B.N``, pandata 是否有内容)；
        代码不存在（腾讯回空 qt）时返回 None

    Raises:
        ValueError: 字段存在但不是数字
    """
    data = (payload.get("data") or {}).get(symbol) or {}
    fields = (data.get("qt") or {}).get(symbol) or []
    if len(fields) < 35 or not fields[3]:
        return None

    quote = UsQuote(
        name=fields[1],
        price=float(fields[3]),
        change=float(fields[31]),
        percent=float(fields[32]),
        open=float(fields[5]),
        high=float(fields[33]),
        low=float(fields[34]),
        prev_close=float(fields[4]),
    )
    pandata = data.get("pandata")
    extended = _parse_extended(pandata, fields[30])
    if extended is not None:
        quote.ext_label, quote.ext_price, quote.ext_percent = extended
    has_pandata = isinstance(pandata, dict) and bool(pandata.get("tag"))
    return quote, fields[2], has_pandata


async def _request_minute(client: httpx.AsyncClient, symbol: str) -> dict:
    response = await client.get(TENCENT_MINUTE_URL, params={"code": symbol})
    response.raise_for_status()
    return response.json()


async def fetch_us_quote(ticker: str) -> UsQuote | None:
    """获取美股行情（含盘前/盘后）

    带点的代码（如 ``BRK.B``）不写交易所后缀时，腾讯照样返回常规行情，却不给 pandata；
    这种情况用返回的完整代码（``BRK.B.N``）再请求一次补上盘外行情。其余代码省略后缀
    不影响 pandata（2026-12 对 AAPL/SPY/IBM/NIO 等实测），一次请求就够。

    Args:
        ticker: 腾讯代码，不含 ``us`` 前缀，如 ``AAPL``、``BRK.B``、``NDX``

    Returns:
        行情数据；代码不存在时返回 None

    Raises:
        QuoteFetchError: 请求失败或返回体解析失败
    """
    symbol = f"us{ticker}"
    try:
        # 国内接口直连，不绕环境变量里的境外代理
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT, trust_env=False) as client:
            parsed = _parse_tencent_minute(await _request_minute(client, symbol), symbol)
            if parsed is None:
                return None
            quote, full_code, has_pandata = parsed
            # 只有带点的代码会丢 pandata；常规时段 pandata 本来就可能为空，不能据此重试，
            # 否则开盘期间每次查询都要请求两次
            if has_pandata or "." not in ticker or full_code in (ticker, ""):
                return quote

            full_symbol = f"us{full_code}"
            retried = _parse_tencent_minute(await _request_minute(client, full_symbol), full_symbol)
            return retried[0] if retried is not None else quote
    except (httpx.HTTPError, ValueError, TypeError) as e:
        raise QuoteFetchError(str(e)) from e


async def _quote_reply(event: QQMessageEvent, ticker: str, display: str | None) -> str:
    """查询行情并生成回复文本；群聊按「群 + 代码」冷却，私聊不限

    Args:
        event: 消息事件
        ticker: 腾讯代码
        display: 回复里显示的代码；为 None 时只回一行价格（qqq 快捷查询）
    """
    group_id = get_group_id(event)
    cooldown_key = f"{group_id}:{ticker}" if group_id is not None else None
    if cooldown_key is not None:
        remaining_time = cooldown_manager.remaining(cooldown_key, config.qqq_cooldown_time)
        if remaining_time > 0:
            return f"冷却中，请等待 {remaining_time} 秒后再试"

    try:
        quote = await fetch_us_quote(ticker)
    except QuoteFetchError as e:
        logger.warning(f"腾讯美股行情请求失败 [{ticker}]: {e}")
        return "获取美股行情失败，请稍后重试"

    if quote is None:
        logger.info(f"腾讯美股行情无此代码: {ticker}")
        return f"没有找到美股代码 {display or ticker}"

    if cooldown_key is not None:
        cooldown_manager.update(cooldown_key)
    return quote.format_message() if display is None else quote.format_with_name(display)


@qqq.handle()
async def handle_qqq_query(event: QQMessageEvent) -> None:
    """qqq 快捷查询：只回一行价格"""
    await qqq.finish(await _quote_reply(event, "QQQ", None))


@us_stock.handle()
async def handle_us_stock_query(
    event: QQMessageEvent, matches: tuple[str, ...] = RegexGroup()
) -> None:
    """$代码 查询：回名称、代码和价格"""
    raw = matches[0]
    await us_stock.finish(await _quote_reply(event, normalize_ticker(raw), raw.strip().upper()))
