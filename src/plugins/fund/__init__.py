"""基金/股票/指数查询插件"""

import re

from nonebot import logger, on_message
from nonebot.adapters.qq import MessageSegment, QQMessageEvent
from nonebot.exception import MatcherException
from nonebot.plugin import PluginMetadata
from nonebot.rule import Rule

from ..group_permission import create_group_rule
from ..qq_helpers import get_plain_text, regex_rule
from .code_identifier import CodeType, identify_code_type
from .config import Config
from .queries import query_by_code_type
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


@fund_query.handle()
async def handle_fund_query(event: QQMessageEvent) -> None:
    """处理基金/股票查询请求

    Args:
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

        if info_text:
            markdown = build_fund_markdown(info_text, holdings_text)
            await fund_query.finish(MessageSegment.markdown(markdown))
        else:
            logger.info(f"未能获取到数据: {code}")
            # 静默失败，不发送任何消息

    except MatcherException:
        return
    except Exception as e:
        logger.error(f"处理查询请求失败 [{code}]: {e}", exc_info=True)
        # 静默失败，不发送任何消息
