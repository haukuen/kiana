"""QQQ（纳斯达克 100 ETF）行情查询插件"""

import time
from dataclasses import dataclass

import httpx
from nonebot import get_plugin_config, logger, on_message
from nonebot.adapters.qq import QQMessageEvent
from nonebot.plugin import PluginMetadata
from nonebot.rule import Rule

from ..group_permission import create_sub_feature_rule
from ..qq_helpers import fullmatch_rule, get_group_id
from .config import Config

__plugin_meta__ = PluginMetadata(
    name="qqq",
    description="QQQ（纳斯达克 100 ETF）实时行情查询",
    usage="发送 qqq 查询最新行情",
    config=Config,
)

# 用分时接口而不是 qt.gtimg.cn/q=usQQQ：后者只有常规时段（美东 9:30-16:00），
# 盘前盘后一直停在收盘价；分时接口的 pandata 带盘前/盘后最新价。
TENCENT_MINUTE_URL = "https://web.ifzq.gtimg.cn/appstock/app/UsMinute/query"
SYMBOL = "usQQQ.OQ"
REQUEST_TIMEOUT = 5.0
DISPLAY_NAME = "纳斯达克100ETF"

# pandata.tag → 显示名。"after" 已于 2026-12-11 盘后实测。
# TODO: 盘前的 "pre" 是推测，还没实测。工作日美东盘前（北京时间冬令时 17:00-22:30，
#  夏令时 16:00-21:30）请求一次 UsMinute，确认 pandata.tag 的实际取值和 time 是否为美东时间；
#  不对就改这里。tag 对不上时盘前价格不显示，日志会记「QQQ 未知的盘外时段标记」。
_SESSION_LABELS = {"pre": "盘前", "after": "盘后"}

config: Config = get_plugin_config(Config)

is_qqq_query_enabled = create_sub_feature_rule(
    config_getter=lambda: config,
    plugin_enabled_attr="qqq_plugin_enabled",
    feature_enabled_attr="qqq_enable_price_query",
    prefix="qqq_",
)

# 不用 on_fullmatch：@机器人 放在末尾时纯文本是 "qqq "，FullmatchRule 不 strip 会失配。
qqq = on_message(
    rule=Rule(is_qqq_query_enabled, fullmatch_rule("qqq", ignorecase=True)),
    priority=5,
    block=True,
)


@dataclass
class QQQQuote:
    """QQQ 行情数据"""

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
        message = f"{self.price:.2f}（{_signed_pct(self.percent)}）"
        if self.ext_label:
            message += f" {self.ext_label} {self.ext_price:.2f}（{_signed_pct(self.ext_percent)}）"
        return message


def _signed_pct(value: float) -> str:
    return f"{'+' if value >= 0 else ''}{value:.2f}%"


class CooldownManager:
    """群聊查询冷却"""

    def __init__(self) -> None:
        # 键是群 openid
        self._last_call: dict[str, float] = {}

    def remaining(self, group_id: str, cooldown_time: int) -> int:
        last_call = self._last_call.get(group_id, 0)
        return max(0, int(last_call + cooldown_time - time.time()))

    def update(self, group_id: str) -> None:
        self._last_call[group_id] = time.time()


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
            logger.info(f"QQQ 未知的盘外时段标记: {pandata}")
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


def _parse_tencent_minute(payload: dict) -> QQQQuote | None:
    """解析腾讯分时接口返回

    ``qt`` 与 qt.gtimg.cn 的字段位置相同：3 现价 4 昨收 5 今开 30 时间 31 涨跌
    32 涨跌幅 33 最高 34 最低。
    """
    try:
        data = payload["data"][SYMBOL]
        fields = data["qt"][SYMBOL]
        quote = QQQQuote(
            name=DISPLAY_NAME,
            price=float(fields[3]),
            change=float(fields[31]),
            percent=float(fields[32]),
            open=float(fields[5]),
            high=float(fields[33]),
            low=float(fields[34]),
            prev_close=float(fields[4]),
        )
    except (KeyError, IndexError, TypeError, ValueError):
        return None

    extended = _parse_extended(data.get("pandata"), fields[30])
    if extended is not None:
        quote.ext_label, quote.ext_price, quote.ext_percent = extended
    return quote


async def fetch_qqq_quote() -> QQQQuote | None:
    """获取 QQQ 行情（含盘前/盘后）"""
    # 国内接口直连，不绕环境变量里的境外代理
    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT, trust_env=False) as client:
        try:
            response = await client.get(TENCENT_MINUTE_URL, params={"code": SYMBOL})
            response.raise_for_status()
            quote = _parse_tencent_minute(response.json())
            if quote is not None:
                return quote
            logger.warning("腾讯行情解析失败")
        except (httpx.HTTPError, ValueError) as e:
            logger.warning(f"腾讯行情请求失败: {e}")

    return None


@qqq.handle()
async def handle_qqq_query(event: QQMessageEvent) -> None:
    """查询行情；群聊带冷却，私聊不限。"""
    group_id = get_group_id(event)
    if group_id is not None:
        remaining_time = cooldown_manager.remaining(group_id, config.qqq_cooldown_time)
        if remaining_time > 0:
            await qqq.finish(f"冷却中，请等待 {remaining_time} 秒后再试")

    quote = await fetch_qqq_quote()
    if quote is None:
        await qqq.finish("获取 QQQ 行情失败，请稍后重试")

    if group_id is not None:
        cooldown_manager.update(group_id)
    await qqq.finish(quote.format_message())
