"""多适配器兼容层：让插件不必直接依赖某一适配器的事件类型。

当前同时接入 OneBot V11（NapCat）与 QQ 官方机器人适配器。两边的事件类、
群标识、用户标识都不同，插件应通过本模块取值，不要在业务代码里写
``isinstance(event, GroupMessageEvent)`` 或直接读 ``event.group_id``。

几条来自真机验证的事实（QQ 官方，已开启"接收所有消息"）：

- 群消息统一推 ``GROUP_MESSAGE_CREATE``，@机器人 时也是它，且 ``to_me`` 为 False，
  不能靠 ``to_me`` 判断是否在对自己说话。
- 群标识是 32 位 openid 字符串而非数字群号，所以分群白/黑名单一律按字符串比较。
- 用户标识是 openid，同一用户在单聊与群聊下的 openid 互不相同，也拿不到 QQ 号。
- ``str(message)`` 在 @机器人 时会以 ``<@openid>`` 开头，``^`` 锚定的正则会失配；
  需要纯文本时用 :func:`get_plain_text`，它依赖的 ``get_plaintext()`` 两个适配器都支持。
"""

from collections.abc import Awaitable, Callable

from nonebot.adapters import Event as BaseEvent
from nonebot.adapters.onebot.v11 import (
    GroupMessageEvent as OneBotGroupMessageEvent,
    MessageEvent as OneBotMessageEvent,
    PrivateMessageEvent as OneBotPrivateMessageEvent,
)
from nonebot.adapters.qq import (
    C2CMessageCreateEvent as QQPrivateMessageEvent,
    GroupMessageCreateEvent as QQGroupMessageEvent,
    QQMessageEvent,
)

# 注意必须用 QQMessageEvent（仅含单聊/群聊两种消息事件），不能用更宽的 qq.Event：
# QQ 的通知事件（退群、入群等）同样继承自 qq.Event，但它们没有消息，取文本会抛异常。
AnyMessageEvent = OneBotMessageEvent | QQMessageEvent
"""任意适配器的消息事件。handler 的 event 参数标注为它，即可同时接收两种适配器的事件。"""


def is_message_event(event: BaseEvent) -> bool:
    """判断是否为任一适配器的消息事件。"""
    return isinstance(event, (OneBotMessageEvent, QQMessageEvent))


def is_group_event(event: BaseEvent) -> bool:
    """判断是否来自群聊。非消息事件一律返回 False。

    QQ 的 ``GroupAtMessageCreateEvent`` 是 ``GroupMessageCreateEvent`` 的子类，已一并覆盖。
    """
    return isinstance(event, (OneBotGroupMessageEvent, QQGroupMessageEvent))


def is_private_event(event: BaseEvent) -> bool:
    """判断是否来自单聊/私聊。非消息事件一律返回 False。"""
    return isinstance(event, (OneBotPrivateMessageEvent, QQPrivateMessageEvent))


def get_group_id(event: BaseEvent) -> str | None:
    """取群标识；非群消息返回 None。

    OneBot 下是数字群号的字符串形式，QQ 官方下是 32 位 openid。
    """
    if isinstance(event, OneBotGroupMessageEvent):
        return str(event.group_id)
    if isinstance(event, QQGroupMessageEvent):
        return event.group_openid
    return None


def get_user_id(event: BaseEvent) -> str | None:
    """取发送者标识；非消息事件返回 None。"""
    if not is_message_event(event):
        return None
    return event.get_user_id()


def get_plain_text(event: BaseEvent) -> str:
    """取消息纯文本：已去掉 @ 段并 strip 首尾空白；取不到返回空串。

    与 ``str(event.get_message())`` 的区别：后者在 @机器人 时会带上 ``<@openid>`` 前缀。
    """
    if not is_message_event(event):
        return ""
    return event.get_plaintext().strip()


def fullmatch_rule(*msgs: str, ignorecase: bool = False) -> Callable[[BaseEvent], Awaitable[bool]]:
    """跨适配器的全文匹配规则，语义同 ``on_fullmatch``，但会先 strip 首尾空白。

    NoneBot 的 ``FullmatchRule`` 是精确相等，@机器人 时文本带前导空格会失配，
    所以 QQ 官方适配器下应改用本规则。
    """
    expected = tuple(m.casefold() for m in msgs) if ignorecase else msgs

    async def rule(event: BaseEvent) -> bool:
        text = get_plain_text(event)
        if not text:
            return False
        return (text.casefold() if ignorecase else text) in expected

    return rule
