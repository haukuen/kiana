"""QQ 官方机器人适配器的公共辅助函数。

插件取群标识、纯文本、被 @ 的人，以及写命令匹配规则，都走这里。

几条来自真机验证与适配器源码的事实：

- 群标识、用户标识都是 32 位 openid 字符串，拿不到群号和 QQ 号。分群白/黑名单一律按
  字符串比较。同一个人在单聊和群聊里的 openid 是同一个（2026-12-04 真机实测；
  官方文档没有明说，换个账号时建议再对一下日志）。
- 适配器在匹配前会去掉开头的 @机器人 段（``bot._check_at_me``），所以 ``<@bot> 金价``
  的纯文本就是 ``金价``。但 @机器人 放在末尾时（``金价 @机器人``）纯文本是 ``"金价 "``，
  NoneBot 自带的 ``on_fullmatch`` / ``on_regex`` 不 strip，会失配——这是本模块
  :func:`fullmatch_rule` / :func:`regex_rule` 存在的理由。
- 退群、入群等通知事件同样继承 ``qq.Event``，但没有消息，取文本会抛异常；
  本模块的函数对它们一律返回空值。
- **@ 指定群成员只有一种写法**（2026-12 真机验证，主动和被动回复都能触发通知）：
  必须是 Markdown 消息（``msg_type=2``），用 ``<qqbot-at-user id="member_openid" />``，
  标签后面要跟文字。纯文本里不行；``<@openid>`` 写法不行；适配器的
  ``MessageSegment.mention_user`` 会序列化成 ``<@openid>``，所以不能用它来 @ 人。
  具体用法见 ``un_nickname.utils.at_tag``。
- 每条消息只能带一个媒体文件（图片/视频/语音/文件），没有合并转发。
- 消息发出后不能编辑。要「点一下再展示」只能挂回调按钮（``action.type=1``）：
  点击推送 ``INTERACTION_CREATE``（需订阅 ``interaction`` intent），收到后必须先
  ``put_interaction`` 应答，否则客户端一直转圈；再用事件最外层 id（``event.event_id``）
  被动回复一条新消息。自定义按钮在文档里标为「内邀开通」，但 2026-12-06 用测试 bot
  真机验证：群聊里自定义回调按钮能正常发出、点击回调能收到，``code=2`` 应答会让客户端
  弹「操作频繁」。其他 bot 不保证同样开通，发送时仍保留失败回退。
- 测试 QQ 的消息语法时**一条一条发、逐条确认**：主动消息在群里限 20 条/分钟，
  连发时后面的会被静默降级（@ 不渲染），很容易误判成「语法不支持」。
"""

import re
from collections.abc import Awaitable, Callable

from nonebot.adapters import Event as BaseEvent
from nonebot.adapters.qq import (
    GroupMessageCreateEvent,
    InteractionCreateEvent,
    QQMessageEvent,
)
from nonebot.consts import REGEX_MATCHED
from nonebot.typing import T_State


def get_group_id(event: BaseEvent) -> str | None:
    """取群标识（32 位 openid）；非群场景返回 None。

    ``GroupAtMessageCreateEvent`` 是 ``GroupMessageCreateEvent`` 的子类，已一并覆盖。
    群里点按钮触发的 ``InteractionCreateEvent`` 也返回所在群，这样分群白/黑名单对按钮同样生效。
    """
    if isinstance(event, GroupMessageCreateEvent):
        return event.group_openid
    if isinstance(event, InteractionCreateEvent):
        return event.group_openid
    return None


def get_user_id(event: BaseEvent) -> str | None:
    """取发送者 openid；非消息事件返回 None。"""
    if isinstance(event, QQMessageEvent):
        return event.get_user_id()
    return None


def get_plain_text(event: BaseEvent) -> str:
    """取消息纯文本（不含 @ 段，已 strip 首尾空白）；非消息事件返回空串。"""
    if isinstance(event, QQMessageEvent):
        return event.get_plaintext().strip()
    return ""


def get_mention_names(event: BaseEvent) -> dict[str, str]:
    """取消息里 @ 的用户 openid → 用户名；没有用户名的不收录，非消息事件返回空字典。

    开头的 @机器人 已被适配器移除，不会出现在这里。
    """
    if not isinstance(event, QQMessageEvent):
        return {}
    return {
        seg.data["user_id"]: seg.data["username"]
        for seg in event.get_message()
        if seg.type == "mention_user" and seg.data.get("user_id") and seg.data.get("username")
    }


def fullmatch_rule(*msgs: str, ignorecase: bool = False) -> Callable[[BaseEvent], Awaitable[bool]]:
    """全文匹配规则，语义同 ``on_fullmatch``，但先 strip 首尾空白再比较。"""
    expected = tuple(m.casefold() for m in msgs) if ignorecase else msgs

    async def rule(event: BaseEvent) -> bool:
        text = get_plain_text(event)
        if not text:
            return False
        return (text.casefold() if ignorecase else text) in expected

    return rule


def regex_rule(pattern: str, flags: int | re.RegexFlag = 0) -> Callable[..., Awaitable[bool]]:
    """正则匹配规则，语义同 ``on_regex``，但匹配对象是 :func:`get_plain_text` 的结果。

    匹配成功时把 :class:`re.Match` 写入 ``state[REGEX_MATCHED]``，
    handler 里可以照常用 ``RegexGroup()`` / ``RegexStr()`` 取分组。
    """
    compiled = re.compile(pattern, flags)

    async def rule(event: BaseEvent, state: T_State) -> bool:
        text = get_plain_text(event)
        if not text:
            return False
        if matched := compiled.search(text):
            state[REGEX_MATCHED] = matched
            return True
        return False

    return rule


__all__ = [
    "fullmatch_rule",
    "get_group_id",
    "get_mention_names",
    "get_plain_text",
    "get_user_id",
    "regex_rule",
]
