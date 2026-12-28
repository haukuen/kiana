"""指数定时播报

中午闭市、下午闭市各推一次上证指数等，发给配置里的群 / 用户。

QQ 官方机器人拿不到交易日历，也不该为此再引一个数据源：休市判断靠报价时间
（``MarketQuote.quote_time``）——休市时腾讯返回的快照停在最后一个交易时点，
日期不是今天就说明今天没开盘，直接不发。周末调休、节假日都自动处理。

定时任务的注册放在 ``on_startup``：cron 时间从配置读，而配置在模块导入时还没加载完。
"""

from datetime import datetime

from apscheduler.triggers.cron import CronTrigger
from nonebot import get_bots, get_driver, logger, require
from nonebot.adapters.qq import Bot as QQBot, MessageSegment

from .data_fetcher import MarketQuote, get_market_quote, to_tencent_symbol
from .formatters import _format_volume, _signed
from .runtime import get_plugin_config_cached

scheduler = require("nonebot_plugin_apscheduler").scheduler
driver = get_driver()

_NOON_JOB_ID = "fund_broadcast_noon"
_CLOSE_JOB_ID = "fund_broadcast_close"

# 播报只要当天快照；多取几天是为了第一行能算出前收盘
_HISTORY_DAYS = 5

# 腾讯指数的成交额是所属交易所口径而非成分股口径（实测深成指 == 深证综指、北证50 == 全北交所个股合计），
# 上证 + 深成指 + 北证50 相加即沪深京三市合计。
_MARKET_AMOUNT_CODES = ("000001.SH", "399001.SZ", "899050.BJ")


def is_trading_day(quote: MarketQuote, now: datetime) -> bool:
    """报价时间是不是今天。休市日腾讯返回的快照停在最后一个交易时点，日期会落后。

    报价时间解析不了（None）时按交易日处理，宁可发一条也不静默。
    """
    if quote.quote_time is None:
        return True
    return quote.quote_time.date() == now.date()


# 两类播报对应的阶段文案。阶段由触发时间点决定，从行情数据上推导不出来：
# 午间的快照和收盘的快照长得一样。
_SESSION_LABELS = {"noon": "午间休市", "close": "已收盘"}


def build_broadcast_message(
    code: str,
    quote: MarketQuote,
    session: str = "close",
    total_amount: float | None = None,
) -> str:
    """生成一条指数播报的 Markdown。

    Args:
        code: 指数代码，未参与文案生成，仅为兼容调用方签名
        quote: 行情快照
        session: ``noon``（午间休市）或 ``close``（已收盘）
        total_amount: 沪深京成交额（元）；传入显示三市合计，None 显示该指数成交额
    """
    safe_name = quote.name.replace("*", "＊").replace("_", "＿").strip()
    if total_amount is None:
        amount_line = f"成交额 {_format_volume(quote.amount)}"
    else:
        amount_line = f"沪深京成交额 {_format_volume(total_amount)}"
    lines = [
        f"**{safe_name}**",
        _SESSION_LABELS.get(session, session),
        f"{quote.price:.2f}（{_signed(quote.change_pct, 2)}%）",
        f"今开 {quote.open:.2f}  最高 {quote.high:.2f}  最低 {quote.low:.2f}",
        amount_line,
    ]
    return "\n".join(lines)


async def fetch_broadcast_quote(code: str) -> MarketQuote | None:
    """拿播报用的指数快照；失败返回 None（只 warning，不抛）"""
    try:
        return await get_market_quote(code, _HISTORY_DAYS)
    except Exception as e:
        logger.opt(exception=True).warning(f"播报行情获取失败 [{code}]: {e}")
        return None


async def send_broadcast(messages: list[str], groups: list[str], users: list[str]) -> None:
    """把播报主动推给配置的群 / 用户。QQ 主动消息可能被用户关掉，失败只记日志。"""
    bot = _get_qq_bot()
    if bot is None:
        logger.warning("[播报] 没有已连接的 QQ Bot，跳过")
        return
    for openid in groups:
        for text in messages:
            try:
                await bot.send_to_group(group_openid=openid, message=MessageSegment.markdown(text))
            except Exception as e:
                logger.warning(f"[播报] 推送到群 {openid[:8]}… 失败: {e}")
    for openid in users:
        for text in messages:
            try:
                await bot.send_to_c2c(openid=openid, message=MessageSegment.markdown(text))
            except Exception as e:
                logger.warning(f"[播报] 推送到用户 {openid[:8]}… 失败: {e}")


def _get_qq_bot() -> QQBot | None:
    for bot in get_bots().values():
        if isinstance(bot, QQBot):
            return bot
    return None


async def _fetch_total_amount(fetched: dict[str, MarketQuote]) -> float | None:
    """沪深京三市成交额合计（元）；任一市场缺失返回 None。"""
    total = 0.0
    for code in _MARKET_AMOUNT_CODES:
        quote = fetched.get(to_tencent_symbol(code)) or await fetch_broadcast_quote(code)
        if quote is None:
            logger.warning(f"[播报] 拿不到 {code} 的成交额，本次合计不可用")
            return None
        total += quote.amount
    return total


async def run_broadcast(session: str) -> None:
    """执行一次播报。``session`` 只用于日志（noon / close）。"""
    config = get_plugin_config_cached()
    if not config.fund_enable_broadcast:
        return
    now = datetime.now()
    fetched: dict[str, MarketQuote] = {}
    tradable: list[tuple[str, MarketQuote]] = []
    for code in config.fund_broadcast_codes:
        quote = await fetch_broadcast_quote(code)
        if quote is None:
            continue
        fetched.setdefault(to_tencent_symbol(code), quote)
        if not is_trading_day(quote, now):
            logger.info(f"[播报] {code} 今日休市，{session} 不发")
            continue
        tradable.append((code, quote))
    if not tradable:
        logger.info(f"[播报] {session} 没有可发的内容")
        return
    total_amount = await _fetch_total_amount(fetched)
    messages = [
        build_broadcast_message(code, quote, session, total_amount)
        for code, quote in tradable
    ]
    await send_broadcast(messages, config.fund_broadcast_groups, config.fund_broadcast_users)
    logger.info(f"[播报] {session} 已发送 {len(messages)} 条")


def _clear_job(job_id: str) -> None:
    job = scheduler.get_job(job_id)
    if job is not None:
        scheduler.remove_job(job_id)


def _add_cron_job(job_id: str, hhmm: str, session: str) -> None:
    """按 ``HH:MM`` 注册 cron；格式不对只 warning，不影响另一个时间点。"""
    try:
        hour, minute = (int(x) for x in hhmm.split(":"))
        trigger = CronTrigger(hour=hour, minute=minute, timezone="Asia/Shanghai")
    except ValueError:
        logger.warning(f"[播报] 时间格式不对，{session} 播报未注册: {hhmm!r}")
        return
    _clear_job(job_id)
    job = scheduler.add_job(
        run_broadcast,
        trigger=trigger,
        args=[session],
        id=job_id,
        replace_existing=True,
        misfire_grace_time=300,
    )
    logger.info(
        f"[播报] {session} 已注册 {hhmm}，scheduler running={scheduler.running}，"
        f"下次触发 {job.next_run_time:%m-%d %H:%M:%S}"
    )


@driver.on_startup
async def _register_broadcast_jobs() -> None:
    if not get_plugin_config_cached().fund_enable_broadcast:
        return
    config = get_plugin_config_cached()
    if config.fund_broadcast_noon_time:
        _add_cron_job(_NOON_JOB_ID, config.fund_broadcast_noon_time, "noon")
    if config.fund_broadcast_close_time:
        _add_cron_job(_CLOSE_JOB_ID, config.fund_broadcast_close_time, "close")
    if config.fund_broadcast_groups or config.fund_broadcast_users:
        logger.info(
            f"[播报] 已注册：午间 {config.fund_broadcast_noon_time or '关'}、"
            f"收盘 {config.fund_broadcast_close_time or '关'}"
        )
    else:
        logger.warning("[播报] 已启用但没有配置播报目标群 / 用户")


__all__ = [
    "build_broadcast_message",
    "is_trading_day",
    "run_broadcast",
    "send_broadcast",
]
