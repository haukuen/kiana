import asyncio
import io
import json
import re
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import httpx
from matplotlib import style
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from nonebot import get_driver, get_plugin_config, logger, on_message, require
from nonebot.adapters.qq import MessageSegment, QQMessageEvent
from nonebot.params import RegexGroup
from nonebot.plugin import PluginMetadata
from nonebot.rule import Rule

from src.storage import get_db

from ..group_permission import create_sub_feature_rule
from ..qq_helpers import fullmatch_rule, get_group_id, regex_rule
from .config import Config

__plugin_meta__ = PluginMetadata(
    name="gold",
    description="实时黄金价格查询和走势图生成",
    usage=(
        "金价 - 查询当前金价\n金价走势 [时间] - 查看金价走势图\n时间格式: 1小时、24小时、7天、1月等"
    ),
    config=Config,
)

config: Config = get_plugin_config(Config)


# ==================== Rule 检查函数 ====================


# 创建金价查询和走势图的群组规则检查函数
is_price_query_enabled = create_sub_feature_rule(
    config_getter=lambda: config,
    plugin_enabled_attr="gold_plugin_enabled",
    feature_enabled_attr="gold_enable_price_query",
    prefix="gold_",
)

is_chart_enabled = create_sub_feature_rule(
    config_getter=lambda: config,
    plugin_enabled_attr="gold_plugin_enabled",
    feature_enabled_attr="gold_enable_chart",
    prefix="gold_",
)


# ==================== 事件响应器 ====================

# 不用 on_fullmatch / on_regex：@机器人 放在末尾时纯文本带尾随空格，自带规则不 strip 会失配。
gold = on_message(rule=Rule(is_price_query_enabled, fullmatch_rule("金价")))
gold_chart = on_message(
    rule=Rule(
        is_chart_enabled,
        regex_rule(r"^(金价走势|金价趋势|黄金走势|黄金趋势|金价图|黄金图)\s*(.*)$"),
    ),
    priority=5,
    block=True,
)


def get_gold_chart_failure_message() -> str:
    return "生成图表失败，请稍后重试"


class CooldownManager:
    """冷却管理器"""

    def __init__(self, cleanup_interval: int = 3600, max_age: int = 86400):
        """初始化冷却管理器

        Args:
            cleanup_interval: 清理检查间隔（秒），默认1小时
            max_age: 冷却记录最大保留时间（秒），默认24小时
        """
        # 键是群标识字符串（QQ 官方下为 32 位 openid）
        self._data: dict[str, float] = {}  # group_id -> last_call_time
        self._cleanup_interval = cleanup_interval
        self._max_age = max_age
        self._last_cleanup = time.time()

    def _maybe_cleanup(self) -> None:
        """检查并执行过期记录清理"""
        current_time = time.time()
        if current_time - self._last_cleanup < self._cleanup_interval:
            return

        # 清理超过 max_age 的记录
        expired_keys = [k for k, v in self._data.items() if current_time - v > self._max_age]
        for key in expired_keys:
            del self._data[key]

        if expired_keys:
            logger.debug(f"冷却管理器清理了 {len(expired_keys)} 条过期记录")

        self._last_cleanup = current_time

    def get_remaining_cooldown(self, group_id: str, cooldown_time: int) -> int:
        """获取剩余冷却时间

        Args:
            group_id: 群标识
            cooldown_time: 冷却时间（秒）

        Returns:
            剩余冷却秒数，0 表示不在冷却中
        """
        self._maybe_cleanup()
        current_time = time.time()
        last_call = self._data.get(group_id, 0)
        remaining = int(last_call + cooldown_time - current_time)
        return max(0, remaining)

    def update(self, group_id: str) -> None:
        """更新群组的最后调用时间"""
        self._data[group_id] = time.time()


# 使用带自动清理的冷却管理器
cooldown_manager = CooldownManager()

PRICE_HISTORY_LIMIT = max(86400, config.price_history_limit)
MIN_WINDOW_SECONDS = config.min_window_seconds
CHART_WINDOW_SECONDS = max(MIN_WINDOW_SECONDS, config.chart_window_hours * 3600)
price_history: deque[tuple[float, float]] = deque(maxlen=PRICE_HISTORY_LIMIT)

_chart_executor = ThreadPoolExecutor(max_workers=1)

scheduler = require("nonebot_plugin_apscheduler").scheduler
driver = get_driver()

db = get_db()


def _init_gold_schema() -> None:
    """初始化金价历史表 schema"""
    db.ensure_schema(
        [
            """
            CREATE TABLE IF NOT EXISTS gold_price_history (
                timestamp REAL PRIMARY KEY,
                price REAL NOT NULL
            )
            """
        ]
    )


async def load_price_history() -> None:
    """从数据库加载最近的价格历史"""
    rows = await db.fetch_all(
        """
        SELECT timestamp, price
        FROM gold_price_history
        ORDER BY timestamp DESC
        LIMIT ?
        """,
        (PRICE_HISTORY_LIMIT,),
    )

    price_history.clear()
    for row in reversed(rows):
        price_history.append((row["timestamp"], row["price"]))

    if rows:
        logger.info(f"已从数据库加载 {len(rows)} 条历史金价数据")


async def persist_price(timestamp: float, price: float) -> None:
    """写入数据库并维护内存中的价格历史"""
    if len(price_history) == PRICE_HISTORY_LIMIT:
        oldest_timestamp, _ = price_history.popleft()
        await db.execute(
            "DELETE FROM gold_price_history WHERE timestamp = ?",
            (oldest_timestamp,),
        )

    price_history.append((timestamp, price))
    await db.execute(
        """
        INSERT OR REPLACE INTO gold_price_history (timestamp, price)
        VALUES (?, ?)
        """,
        (timestamp, price),
    )


def _fetch_gold_price_sync() -> float | None:
    """同步获取金价

    Returns:
        float | None: 金价，失败时返回 None
    """
    try:
        with httpx.Client(timeout=10.0) as client:
            response = client.post(
                config.API_URL, content=config.API_PAYLOAD, headers=config.API_HEADERS
            )
            response.raise_for_status()
            json_data = response.json()

            # 解析金价数据
            if json_data.get("success"):
                return float(json_data["data"]["FQAMBPRCZ1"]["zBuyPrc"])

            logger.warning("API 返回 success=False")
            return None

    except httpx.HTTPStatusError as e:
        logger.opt(exception=True).error(f"HTTP 状态错误: {e}")
        return None
    except httpx.RequestError as e:
        logger.opt(exception=True).error(f"HTTP 请求失败: {e}")
        return None
    except (KeyError, ValueError) as e:
        logger.opt(exception=True).error(f"解析金价数据失败: {e}")
        return None
    except Exception as e:
        logger.opt(exception=True).error(f"获取金价失败（未知错误）: {e}")
        return None


async def fetch_gold_price() -> float | None:
    """获取金价

    使用 asyncio.to_thread 包装同步请求，避免阻塞事件循环

    Returns:
        float | None: 金价，失败时返回 None
    """
    return await asyncio.to_thread(_fetch_gold_price_sync)


@scheduler.scheduled_job("interval", seconds=config.price_fetch_interval)
async def record_price():
    """定时记录金价"""
    # 检查插件是否启用
    if not config.gold_plugin_enabled:
        return

    price = await fetch_gold_price()
    if price is None:
        return

    if price_history:
        last_price = price_history[-1][1]
        if last_price == price:
            logger.debug(f"金价未变化 ({price})，跳过记录")
            return

    current_time = time.time()
    await persist_price(current_time, price)


def _cluster_segments(
    data: list[tuple[float, float]], gap_threshold: int = 1800
) -> list[list[tuple[float, float]]]:
    """将 (timestamp, price) 数据按时间间隔聚类为交易时段。

    Args:
        data: 按时间升序排列的 (timestamp, price) 列表。
        gap_threshold: 间隔阈值（秒），超过此值认为是不同交易时段。默认 1800 (30 分钟)。

    Returns:
        交易时段列表，每个时段为一个点列表。
    """
    segments: list[list[tuple[float, float]]] = []
    if not data:
        return segments

    current: list[tuple[float, float]] = [data[0]]
    for i in range(1, len(data)):
        if data[i][0] - data[i - 1][0] > gap_threshold:
            segments.append(current)
            current = []
        current.append(data[i])
    segments.append(current)
    return segments


def _select_chart_ticks(
    xs: list[int],
    segments: list[list[tuple[float, float]]],
    window_seconds: int,
    max_ticks: int = 8,
) -> tuple[list[int], list[str]]:
    if not xs or max_ticks <= 0:
        return [], []

    flat_times = [t for seg in segments for t, _ in seg]
    if not flat_times:
        return [], []

    tick_count = min(max_ticks, len(xs))
    if tick_count == 1:
        tick_indices = [0]
    else:
        tick_indices = [round(i * (len(xs) - 1) / (tick_count - 1)) for i in range(tick_count)]

    # round 在少量数据时可能产生重复下标，保序去重。
    tick_indices = list(dict.fromkeys(tick_indices))

    tick_positions = [xs[i] for i in tick_indices]
    if window_seconds < 24 * 3600:
        label_format = "%H:%M"
    elif window_seconds < 7 * 86400:
        label_format = "%m/%d %H:%M"
    else:
        label_format = "%m/%d"

    tick_labels = [
        datetime.fromtimestamp(flat_times[i]).astimezone().strftime(label_format)
        for i in tick_indices
    ]
    return tick_positions, tick_labels


def generate_chart(window_seconds: int | None = None) -> bytes:
    """生成金价走势图

    在后台线程里执行，所以不能用 ``pyplot``：它的全局状态机不是线程安全的，
    而且默认后端可能是 TkAgg 这类 GUI 后端，在没有显示器 / 非主线程下会出错。
    这里用面向对象的 ``Figure`` + ``FigureCanvasAgg``，不依赖全局状态，也不弹窗。
    """
    effective_window = (
        CHART_WINDOW_SECONDS if window_seconds is None else max(MIN_WINDOW_SECONDS, window_seconds)
    )
    cutoff = time.time() - effective_window
    window_data = [(t, p) for t, p in price_history if t >= cutoff]
    if len(window_data) < 2:
        window_data = list(price_history)

    # 按交易时段聚类
    segments = _cluster_segments(window_data, gap_threshold=1800)

    # 展平为连续 x 轴
    xs: list[int] = []
    ys: list[float] = []
    x = 0
    for seg in segments:
        seg_xs = list(range(x, x + len(seg)))
        seg_ys = [p for _, p in seg]
        xs.extend(seg_xs)
        ys.extend(seg_ys)

        x += len(seg)

    tick_positions, tick_labels = _select_chart_ticks(xs, segments, effective_window)

    # style.context 只在本块内应用样式表，不污染全局 rcParams
    with style.context("bmh"):
        fig = Figure(figsize=(12, 6))
        FigureCanvasAgg(fig)
        axis = fig.add_subplot(111)
        axis.plot(xs, ys)
        axis.set_xticks(tick_positions)
        axis.set_xticklabels(tick_labels, rotation=30, ha="right")
        axis.grid(False, axis="x")
        axis.grid(True, axis="y")
        fig.subplots_adjust(bottom=0.2)

        buf = io.BytesIO()
        fig.savefig(buf, format="PNG")
    return buf.getvalue()


# 群聊带冷却，私聊不限
@gold.handle()
async def handle_gold_query(event: QQMessageEvent) -> None:
    """处理金价查询（群聊带冷却，私聊不限）"""
    group_id = get_group_id(event)

    if group_id is not None:
        remaining_time = cooldown_manager.get_remaining_cooldown(group_id, config.cooldown_time)
        if remaining_time > 0:
            await gold.finish(f"冷却中，请等待 {remaining_time} 秒后再试")

    price = await fetch_gold_price()
    if price is not None:
        if group_id is not None:
            cooldown_manager.update(group_id)
        await gold.finish(f"{price}")
    else:
        await gold.finish("获取金价失败")


@gold_chart.handle()
async def handle_gold_chart(event: QQMessageEvent, matches: tuple[str, str] = RegexGroup()) -> None:
    """处理金价走势图请求"""
    if len(price_history) < 2:
        await gold_chart.finish("数据收集中，请稍后再试")
        return

    suffix = matches[1].strip() if len(matches) > 1 else ""
    custom_window: int | None = None

    if suffix:
        parsed_window = parse_window_spec(suffix)
        if parsed_window is None:
            await gold_chart.finish("我听不懂哦")
            return
        custom_window = parsed_window

    try:
        loop = asyncio.get_running_loop()
        image_data = await loop.run_in_executor(_chart_executor, generate_chart, custom_window)
        # QQ 官方的 image() 只接受 URL，本地 PNG 要用 file_image() 走上传接口
        await gold_chart.send(MessageSegment.file_image(image_data))
    except Exception as e:
        logger.opt(exception=True).error(f"生成金价走势图失败: {e}")
        await gold_chart.send(get_gold_chart_failure_message())


@driver.on_startup
async def init_gold_plugin():
    """初始化金价插件：创建表并加载历史数据"""
    _init_gold_schema()
    await load_price_history()


WINDOW_PATTERN = re.compile(
    r"(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>分钟|分|min|m|小时|时|h|天|日|d|周|星期|w|月)",
    re.IGNORECASE,
)


def parse_window_spec(spec: str) -> int | None:
    match = WINDOW_PATTERN.search(spec)
    if not match:
        return None

    value = float(match.group("value"))
    unit = match.group("unit").lower()

    if unit in {"分钟", "分", "min", "m"}:
        base = 60
    elif unit in {"小时", "时", "h"}:
        base = 3600
    elif unit in {"天", "日", "d"}:
        base = 86400
    elif unit in {"周", "星期", "w"}:
        base = 7 * 86400
    elif unit == "月":
        base = 30 * 86400
    else:
        return None

    seconds = int(value * base)
    if seconds <= 0:
        return None
    return max(MIN_WINDOW_SECONDS, seconds)
