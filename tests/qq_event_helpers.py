"""QQ 官方适配器测试共用的事件与 Bot 构造辅助函数。

事件结构按真机抓到的 ``GROUP_MESSAGE_CREATE`` / ``C2C_MESSAGE_CREATE`` 载荷构造，
走适配器的 ``payload_to_event``，这样模型校验和默认值与线上保持一致。
"""

from nonebot.adapters.qq import (
    Adapter as QQAdapter,
    Bot as QQBot,
    C2CMessageCreateEvent,
    GroupMessageCreateEvent,
    InteractionCreateEvent,
)
from nonebot.adapters.qq.config import BotInfo as QQBotInfo
from nonebot.adapters.qq.models import Dispatch

BOT_OPENID = "E72D2BB8EA2DF36A0F5B86B76B12464C"
BOT_APP_ID = "1906614569"
GROUP_OPENID = "8801E068A85FA4E410716B0ED0715DC0"
USER_OPENID = "A1B2C3D4E5F6A1B2C3D4E5F6A1B2C3D4"
OTHER_OPENID = "F1E2D3C4B5A6F1E2D3C4B5A6F1E2D3C4"
PRIVATE_OPENID = "0F1E2D3C4B5A60F1E2D3C4B5A60F1E2D"

_DEFAULT_TIMESTAMP = "2026-12-04T20:00:00+08:00"


def mention(
    openid: str,
    username: str = "成员",
    *,
    is_bot: bool = False,
) -> dict:
    """构造一条 mentions 条目（消息里 @ 某人）。"""
    return {
        "scope": "single",
        "bot": is_bot,
        "id": openid,
        "is_you": is_bot,
        "member_openid": openid,
        "member_role": "member",
        "username": "机器人" if is_bot else username,
    }


def at_bot() -> list[dict]:
    """@机器人 自己的 mentions 列表。"""
    return [mention(BOT_OPENID, is_bot=True)]


def make_group_event(
    content: str,
    *,
    message_id: str = "ROBOT1.0_msg",
    user_openid: str = USER_OPENID,
    username: str = "测试用户",
    member_role: str = "member",
    group_openid: str = GROUP_OPENID,
    mentions: list[dict] | None = None,
    attachments: list[dict] | None = None,
) -> GroupMessageCreateEvent:
    """创建一条 QQ 官方群消息事件。"""
    data: dict = {
        "id": message_id,
        "content": content,
        "timestamp": _DEFAULT_TIMESTAMP,
        "message_type": 0,
        "author": {
            "id": user_openid,
            "member_openid": user_openid,
            "member_role": member_role,
            "username": username,
            "bot": False,
        },
        "group_id": group_openid,
        "group_openid": group_openid,
    }
    if mentions is not None:
        data["mentions"] = mentions
    if attachments is not None:
        data["attachments"] = attachments
    event = QQAdapter.payload_to_event(
        Dispatch(opcode=0, data=data, type="GROUP_MESSAGE_CREATE", id="dispatch")
    )
    assert isinstance(event, GroupMessageCreateEvent)
    return event


def make_private_event(
    content: str,
    *,
    message_id: str = "ROBOT1.0_msg",
    user_openid: str = PRIVATE_OPENID,
    username: str = "测试用户",
) -> C2CMessageCreateEvent:
    """创建一条 QQ 官方单聊消息事件。"""
    event = QQAdapter.payload_to_event(
        Dispatch(
            opcode=0,
            type="C2C_MESSAGE_CREATE",
            id="dispatch",
            data={
                "id": message_id,
                "content": content,
                "timestamp": _DEFAULT_TIMESTAMP,
                "message_type": 0,
                "author": {"id": user_openid, "user_openid": user_openid, "username": username},
            },
        )
    )
    assert isinstance(event, C2CMessageCreateEvent)
    return event


def make_interaction_event(
    button_data: str,
    *,
    interaction_id: str = "06915133-7aef-46ed-94f7-c50939e285ae",
    user_openid: str = USER_OPENID,
    group_openid: str | None = GROUP_OPENID,
) -> InteractionCreateEvent:
    """创建一条按钮回调事件（``INTERACTION_CREATE``，type=11）。

    结构按官方文档「互动事件」示例；``group_openid=None`` 时构造单聊场景。
    """
    data: dict = {
        "application_id": BOT_APP_ID,
        "data": {"resolved": {"button_data": button_data, "button_id": "holdings"}, "type": 11},
        "id": interaction_id,
        "timestamp": _DEFAULT_TIMESTAMP,
        "type": 11,
        "version": 1,
    }
    if group_openid is None:
        data |= {"chat_type": 2, "scene": "c2c", "user_openid": user_openid}
    else:
        data |= {
            "chat_type": 1,
            "scene": "group",
            "group_openid": group_openid,
            "group_member_openid": user_openid,
        }
    event = QQAdapter.payload_to_event(
        Dispatch(
            opcode=0,
            data=data,
            type="INTERACTION_CREATE",
            id=f"INTERACTION_CREATE:{interaction_id}",
        )
    )
    assert isinstance(event, InteractionCreateEvent)
    return event


def bot_info() -> QQBotInfo:
    """QQ 适配器的 Bot 构造函数要求传入 bot_info（NoneBot 的 create_bot 不提供）。"""
    return QQBotInfo(id=BOT_APP_ID, token="", secret="test-secret")


def make_bot() -> QQBot:
    """直接构造一个 QQ Bot 实例（不经 nonebug，用于不经 Matcher 的单元测试）。"""
    from nonebot import get_driver

    adapter = next(a for a in get_driver()._adapters.values() if isinstance(a, QQAdapter))
    return QQBot(adapter, BOT_APP_ID, bot_info())
