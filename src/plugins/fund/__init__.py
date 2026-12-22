"""基金/股票/指数查询插件"""

import re
import time

from nonebot import logger, on_message, on_type
from nonebot.adapters.qq import (
    Bot as QQBot,
    InteractionCreateEvent,
    MessageSegment,
    QQMessageEvent,
)
from nonebot.adapters.qq.exception import ActionFailed, RateLimitException
from nonebot.adapters.qq.models import (
    Action,
    Button,
    InlineKeyboard,
    InlineKeyboardRow,
    MessageKeyboard,
    Permission,
    RenderData,
)
from nonebot.exception import MatcherException
from nonebot.plugin import PluginMetadata
from nonebot.rule import Rule

from ..group_permission import create_group_rule
from ..qq_helpers import get_group_id, get_plain_text, regex_rule
from . import broadcast
from .code_identifier import CodeType, identify_code_type
from .config import Config
from .queries import query_by_code_type, query_fund_holdings
from .runtime import get_plugin_config_cached

__plugin_meta__ = PluginMetadata(
    name="fund",
    description="基金查询插件",
    usage=(
        "发送代码查询信息:\n"
        "- 场外基金: 018957、002170\n"
        "- 场内ETF: 510300、159915\n"
        "- 场内LOF: 163406、501018\n"
        "- 个股(需带交易所): 000001.SZ、600000.SH、920029.BJ\n"
        "- 指数: 000001.SH、399001.SZ"
    ),
    config=Config,
)

# 创建群组规则检查函数
fund_group_rule = create_group_rule(
    config_getter=get_plugin_config_cached,
    plugin_enabled_attr="fund_plugin_enabled",
    prefix="fund_",
)


# QQ 官方没有合并转发，改用 Markdown 消息：一个标题 + 正文。
fund_query = on_message(
    rule=Rule(fund_group_rule, regex_rule(r"^(\d{6}|\d{6}\.(SZ|SH|BJ))$", re.IGNORECASE)),
    block=False,
)


def _safe_title(name: str) -> str:
    """把基金/股票名称包成 Markdown 加粗标题。

    名称来自外部数据，可能含 ``*`` / ``_`` / ``~`` 这类会被 Markdown 当成语法的字符，
    放进 ``**...**`` 里会破坏加粗结构。QQ 的 Markdown 不支持反斜杠转义
    （``\\+`` 会原样显示），所以直接替换成不会触发语法的等价字符。
    """
    safe = name.replace("*", "＊").replace("_", "＿").replace("~", "～").replace("`", "｀").strip()
    return f"**{safe}**"


_SECTION_TITLE = re.compile(r"[^:]*[:：]\s*$")
"""小节标题行：以冒号结尾且冒号后没有内容，如 ``最近交易日收益:``、``阶段收益:``。"""


def _is_section_title(line: str) -> bool:
    return bool(_SECTION_TITLE.match(line))


_NUMBERED_ITEM = re.compile(r"^\d+[.、)]\s*")


def _as_list_item(line: str) -> str:
    """给条目加列表标记。

    原文自带序号（``1. 兆易创新``）的不再加 ``-``，否则会变成「圆点 + 序号」双重标记；
    这种行直接交给 Markdown 的有序列表语法。
    """
    return line if _NUMBERED_ITEM.match(line) else f"- {line}"


def _render_section(lines: list[str]) -> str:
    """把一个 section 的正文行排成紧凑的 Markdown。

    QQ 的 Markdown 会把段落内的单个换行渲染成换行，所以同一小节的条目用列表
    （每项一行）而不是「每行之间空一行」——后者会把消息高度翻倍。
    小节标题（``最近交易日收益:`` 这类以冒号结尾的行）加粗，并和上文的列表用空行隔开，
    否则后面的条目会被并进前一个列表。
    只有一项时不加列表标记（单独一个圆点很突兀），按普通段落输出。
    """
    blocks: list[str] = []
    items: list[str] = []

    def flush() -> None:
        if not items:
            return
        if len(items) == 1:
            blocks.append(items[0])
        else:
            blocks.append("\n".join(_as_list_item(item) for item in items))
        items.clear()

    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        if _is_section_title(line):
            flush()
            blocks.append(f"**{line}**")
        else:
            items.append(line)
    flush()
    return "\n\n".join(blocks)


def build_fund_markdown(info_text: str, holdings_text: str | None) -> str:
    """把原来的合并转发节点文本转成一条 Markdown。

    原文本第一行是名称，其余是 ``键: 值`` 行 / 小节标题行。标题行加粗；
    正文按 :func:`_render_section` 排成「小节标题 + 紧凑列表」。
    正文是我们自己格式化的确定性内容（日期、数字、百分比），不做转义。
    """
    sections = [info_text] if holdings_text is None else [info_text, holdings_text]

    blocks: list[str] = []
    for section in sections:
        lines = section.splitlines()
        if not lines:
            continue
        body = _render_section(lines[1:])
        blocks.append("\n\n".join(b for b in (_safe_title(lines[0]), body) if b))

    return "\n\n".join(blocks)


# ---------- 十大重仓股按钮 ----------
#
# QQ 消息发出后不能编辑，也没有折叠，所以「默认不展示、点了才展示」只能做成：
# 基金回复下挂一个回调按钮，点击推送 INTERACTION_CREATE，再被动回复一条持仓消息。

HOLDINGS_BUTTON_PREFIX = "fund_holdings:"
"""按钮 data 的前缀，后接 6 位基金代码；回调里靠它认出是本插件的按钮。"""

_HOLDINGS_COOLDOWN_SECONDS = 30
"""同一群（私聊按用户）同一只基金的冷却时间，防止群里多人连点刷屏、耗被动回复额度。"""

_holdings_last_click: dict[tuple[str, str], float] = {}


def build_holdings_keyboard(code: str) -> MessageKeyboard:
    """构造「十大重仓股」回调按钮（所有人可点）。"""
    return MessageKeyboard(
        content=InlineKeyboard(
            rows=[
                InlineKeyboardRow(
                    buttons=[
                        Button(
                            id="holdings",
                            render_data=RenderData(
                                label="十大重仓股", visited_label="十大重仓股", style=1
                            ),
                            action=Action(
                                type=1,
                                permission=Permission(type=2),
                                data=f"{HOLDINGS_BUTTON_PREFIX}{code}",
                                unsupport_tips="当前 QQ 版本不支持按钮，请升级后再试",
                            ),
                        )
                    ]
                )
            ]
        )
    )


def _should_attach_holdings_button(code_type: CodeType, holdings_text: str | None) -> bool:
    """只有场外基金、且这次回复没有附带持仓时才挂按钮。"""
    if code_type != CodeType.OFF_MARKET_FUND or holdings_text is not None:
        return False
    return get_plugin_config_cached().fund_holdings_button


async def _send_with_holdings_button(bot: QQBot, event: QQMessageEvent, markdown: str, code: str):
    """发送带按钮的基金回复；按钮被拒（如未开通自定义按钮）时退回纯 Markdown。

    限频错误不回退：再发一次只会继续被限。
    """
    segment = MessageSegment.markdown(markdown)
    try:
        await bot.send(event, segment + MessageSegment.keyboard(build_holdings_keyboard(code)))
    except RateLimitException:
        raise
    except ActionFailed as e:
        logger.warning(f"带按钮的基金回复发送失败，改发不带按钮的版本 [{code}]: {e}")
        await bot.send(event, segment)


@fund_query.handle()
async def handle_fund_query(bot: QQBot, event: QQMessageEvent) -> None:
    """处理基金/股票查询请求

    Args:
        bot: QQ Bot 实例
        event: 消息事件
    """
    code = get_plain_text(event)

    try:
        # 识别代码类型
        code_type = identify_code_type(code)

        if code_type == CodeType.UNKNOWN:
            logger.info(f"未识别的代码类型: {code}")
            return  # 静默失败

        # 查询数据
        info_text, holdings_text = await query_by_code_type(code, code_type)

        if not info_text:
            logger.info(f"未能获取到数据: {code}")
            return  # 静默失败，不发送任何消息

        markdown = build_fund_markdown(info_text, holdings_text)
        if _should_attach_holdings_button(code_type, holdings_text):
            await _send_with_holdings_button(bot, event, markdown, code)
        else:
            await fund_query.finish(MessageSegment.markdown(markdown))

    except MatcherException:
        return
    except Exception as e:
        logger.opt(exception=True).error(f"处理查询请求失败 [{code}]: {e}")
        # 静默失败，不发送任何消息


def _parse_holdings_button(event: InteractionCreateEvent) -> str | None:
    """从按钮回调里取基金代码；不是本插件的按钮或代码非法时返回 None。"""
    data = event.data.resolved.button_data or ""
    if not data.startswith(HOLDINGS_BUTTON_PREFIX):
        return None
    code = data.removeprefix(HOLDINGS_BUTTON_PREFIX)
    if identify_code_type(code) != CodeType.OFF_MARKET_FUND:
        return None
    return code


async def _is_holdings_button(event: InteractionCreateEvent) -> bool:
    return _parse_holdings_button(event) is not None


def _in_cooldown(event: InteractionCreateEvent, code: str) -> bool:
    """检查并记录点击；冷却期内返回 True。"""
    now = time.monotonic()
    if len(_holdings_last_click) > 512:
        expired = [
            k for k, t in _holdings_last_click.items() if now - t >= _HOLDINGS_COOLDOWN_SECONDS
        ]
        for k in expired:
            del _holdings_last_click[k]

    key = (get_group_id(event) or event.get_user_id(), code)
    last = _holdings_last_click.get(key)
    if last is not None and now - last < _HOLDINGS_COOLDOWN_SECONDS:
        return True
    _holdings_last_click[key] = now
    return False


def build_holdings_markdown(code: str, holdings_text: str) -> str:
    """持仓单独成一条消息时，标题带上基金代码，群里多人点不同基金时分得清。"""
    title, *rest = holdings_text.splitlines()
    if code not in title:
        title = f"{code} {title}"
    return build_fund_markdown("\n".join([title, *rest]), None)


holdings_button = on_type(InteractionCreateEvent, rule=Rule(fund_group_rule, _is_holdings_button))


@holdings_button.handle()
async def handle_holdings_button(bot: QQBot, event: InteractionCreateEvent) -> None:
    """处理「十大重仓股」按钮点击

    先应答互动事件（不应答客户端会一直转圈），再查持仓、被动回复一条新消息。
    持仓接口较慢，所以应答放在查询之前。
    """
    code = _parse_holdings_button(event)
    if code is None:
        return

    try:
        if _in_cooldown(event, code):
            await bot.put_interaction(interaction_id=event.id, code=2)  # 操作频繁
            return
        await bot.put_interaction(interaction_id=event.id, code=0)
    except ActionFailed as e:
        logger.warning(f"应答按钮互动失败 [{code}]: {e}")

    try:
        holdings_text = await query_fund_holdings(code)
        if holdings_text is None:
            await holdings_button.finish(f"暂时获取不到 {code} 的十大重仓股，请稍后再试")
        await holdings_button.finish(
            MessageSegment.markdown(build_holdings_markdown(code, holdings_text))
        )
    except MatcherException:
        return
    except Exception as e:
        logger.opt(exception=True).error(f"处理十大重仓股按钮失败 [{code}]: {e}")
