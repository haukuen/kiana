import re

from nonebot import get_plugin_config
from nonebot.adapters.qq import Message

from .config import Config

config: Config = get_plugin_config(Config)

# 昵称/集合名允许的字符：汉字、字母、数字，以及 emoji。
# emoji 含 ZWJ 与变体选择符，以支持 ✌️、👨‍👩‍👧‍👦 等组合写法。
NAME_CHARS = (
    r"\u4e00-\u9fa5"  # 汉字
    r"a-zA-Z0-9"  # 字母数字
    r"\u200d"  # ZWJ
    r"\u2600-\u27bf"  # 杂项符号与装饰符号（含 ✌ ❤ 等）
    r"\u2b00-\u2bff"  # 杂项符号与箭头
    r"\ufe00-\ufe0f"  # 变体选择符
    r"\U0001f000-\U0001faff"  # 表情符号区
    r"\U0001fc00-\U0001fcff"  # 兼容表情符号
)

# 正则表达式常量
VALID_NICKNAME_PATTERN = re.compile(rf"^[{NAME_CHARS}]+$")
# 捕获 at 昵称：'at' 后可有一个空格，名字由上述字符组成，
# 名字后不能再跟名字字符（避免贪婪吞掉后续中文，也兼容中文标点/句尾）。
AT_NICKNAME_PATTERN = re.compile(rf"\bat ?([{NAME_CHARS}]+)(?![{NAME_CHARS}])")

# QQ 官方单条文本消息有长度上限，昵称列表过长时分多条发送。
# 取 1000 字符留出余量。
MESSAGE_MAX_CHARS = 1000

_MARKDOWN_SYNTAX_CHARS = re.compile(r"([*_`#>\[\]~\\])")


def escape_markdown(text: str) -> str:
    """转义用户原文里会被 Markdown 当成语法的字符。

    替换消息是一条 Markdown（@ 成员只能放在 Markdown 里），而原话是用户随便打的字，
    ``*`` ``_`` ``[`` 这类字符不转义就会被吃掉。只转义真正的语法字符——
    ``+`` ``-`` ``.`` ``(`` 这些本来就不是语法，转义它们反而会多显示一个反斜杠。
    """
    return _MARKDOWN_SYNTAX_CHARS.sub(r"\\\1", text)


def at_tag(openid: str) -> str:
    """生成 @ 指定群成员的 Markdown 标签。

    QQ 官方机器人 @ 指定成员**只有这一种写法**（2026-12 真机验证）：
    必须放在 Markdown 消息里（``msg_type=2``），用 ``<qqbot-at-user id="..." />``，
    id 填该成员的 member_openid，标签后面要跟文字。纯文本里不行，``<@openid>`` 写法也不行。
    """
    return f'<qqbot-at-user id="{openid}" />'


def is_valid_nickname(nickname: str) -> bool:
    """检查昵称格式是否有效"""
    return bool(VALID_NICKNAME_PATTERN.match(nickname))


def validate_nickname(nickname: str) -> str | None:
    """验证昵称，返回错误消息或 None（表示验证通过）"""
    if not nickname:
        return "昵称不能为空！"
    if len(nickname) > config.max_nickname_length:
        return f"昵称过长（最多{config.max_nickname_length}字符）"
    if not is_valid_nickname(nickname):
        return "昵称只能包含汉字、字母、数字和表情！"
    return None


def validate_collection_name(name: str) -> str | None:
    """验证集合名，返回错误消息或 None（表示验证通过）"""
    if not name:
        return "集合名不能为空！"
    if len(name) > config.max_collection_name_length:
        return f"集合名过长（最多{config.max_collection_name_length}字符）"
    if not is_valid_nickname(name):
        return "集合名只能包含汉字、字母、数字和表情！"
    return None


def extract_at_qq_from_message(msg: Message) -> str | None:
    """从消息中提取第一个 @目标的 openid"""
    return next(
        (seg.data.get("user_id") for seg in msg if seg.type == "mention_user"),
        None,
    )


def extract_at_qq_and_nickname(msg: Message) -> tuple[str | None, str | None]:
    """从消息中提取 @目标的 openid 和昵称"""
    at_qq = extract_at_qq_from_message(msg)

    if not at_qq:
        return None, None

    text = msg.extract_plain_text().strip()
    _, _, nickname_part = text.partition("昵称")
    if not nickname_part:
        return at_qq, None

    nickname = nickname_part.strip()
    return at_qq, nickname


def extract_all_at_qq(msg: Message) -> list[str]:
    """从消息中提取所有 @目标的 openid（去重，保持出现顺序）"""
    result = [
        str(seg.data["user_id"])
        for seg in msg
        if seg.type == "mention_user" and seg.data.get("user_id")
    ]
    return list(dict.fromkeys(result))


def parse_delete_command(text: str) -> list[str] | None:
    """解析删除昵称命令，返回要删除的昵称列表"""
    command_match = re.match(r"^(删除昵称|移除昵称)\s+(.+)$", text)
    if not command_match:
        return None

    nickname_part = command_match.group(2).strip()
    # 清掉残留的「@数字」；纯文本里不带 mention 段，这里只是兜底
    nickname_part = re.sub(r"@\d+", "", nickname_part).strip()

    if not nickname_part:
        return None

    return [n.strip() for n in nickname_part.split() if n.strip()]


def parse_collection_name_from_command(text: str, prefix: str) -> str | None:
    """从命令中提取集合名"""
    if not text.startswith(prefix):
        return None
    rest = text[len(prefix) :].strip()
    parts = rest.split()
    return parts[0] if parts else None


def split_nickname_list(
    nicknames: list[str], max_chars: int = MESSAGE_MAX_CHARS
) -> list[list[str]]:
    """将昵称列表按累计长度切分为多段

    Args:
        nicknames: 昵称列表
        max_chars: 单段最大字符数（按 ", ".join 后的长度计）

    Returns:
        切分后的昵称段列表，每段 join 后不超过 max_chars
    """
    groups: list[list[str]] = []
    current: list[str] = []
    current_len = 0
    for name in nicknames:
        extra = len(name) + (2 if current else 0)
        if current and current_len + extra > max_chars:
            groups.append(current)
            current = []
            current_len = 0
            extra = len(name)
        current.append(name)
        current_len += extra
    if current:
        groups.append(current)
    return groups


def build_delete_reply(success: list[str], not_found: list[str]) -> str:
    """构建删除昵称的回复消息"""
    reply = []
    if success:
        reply.append(f"成功删除昵称：{' '.join(success)}")
    if not_found:
        reply.append(f"以下昵称不存在：{' '.join(not_found)}")

    return "\n".join(reply) if reply else "未删除任何昵称"
