"""兼容层 adapter_compat 的单元测试。

事件构造方式与真机验证时抓到的 QQ 官方事件结构保持一致，包括几个关键事实：
群消息统一是 GROUP_MESSAGE_CREATE、@机器人 时 content 以 <@openid> 开头、
群标识是 32 位 openid 字符串。
"""

from nonebot.adapters import Event as BaseEvent
from nonebot.adapters.onebot.v11 import (
    GroupMessageEvent,
    Message,
    PrivateMessageEvent,
)
from nonebot.adapters.onebot.v11.event import Sender
from nonebot.adapters.qq import Adapter, GroupMemberRemoveEvent
from nonebot.adapters.qq.models import Dispatch

from src.plugins import adapter_compat as ac

BOT_OPENID = "E72D2BB8EA2DF36A0F5B86B76B12464C"
GROUP_OPENID = "8801E068A85FA4E410716B0ED0715DC0"


def onebot_group(text: str, group_id: int = 200001, user_id: int = 100001) -> GroupMessageEvent:
    return GroupMessageEvent(
        time=1,
        self_id=99,
        post_type="message",
        sub_type="normal",
        user_id=user_id,
        message_type="group",
        group_id=group_id,
        message_id=1,
        message=Message(text),
        original_message=Message(text),
        raw_message=text,
        font=0,
        sender=Sender(user_id=user_id, nickname="u", card="", role="member"),
    )


def onebot_private(text: str, user_id: int = 100001) -> PrivateMessageEvent:
    return PrivateMessageEvent(
        time=1,
        self_id=99,
        post_type="message",
        sub_type="friend",
        user_id=user_id,
        message_type="private",
        message_id=1,
        message=Message(text),
        original_message=Message(text),
        raw_message=text,
        font=0,
        sender=Sender(user_id=user_id, nickname="u", card="", role="member"),
    )


def _mention(openid: str, *, is_you: bool) -> dict:
    return {
        "scope": "single",
        "bot": is_you,
        "id": openid,
        "is_you": is_you,
        "member_openid": openid,
        "member_role": "member",
        "username": "bot" if is_you else "other",
    }


def qq_group(
    content: str,
    *,
    mentions: list[dict] | None = None,
    event_type: str = "GROUP_MESSAGE_CREATE",
):
    data: dict = {
        "id": "ROBOT1.0_msg",
        "content": content,
        "timestamp": "2026-07-21T08:00:00+08:00",
        "message_type": 0,
        "author": {
            "id": "MEMBER",
            "member_openid": "MEMBER",
            "member_role": "member",
            "username": "u",
            "bot": False,
        },
        "group_id": GROUP_OPENID,
        "group_openid": GROUP_OPENID,
    }
    if mentions:
        data["mentions"] = mentions
    return Adapter.payload_to_event(Dispatch(opcode=0, data=data, type=event_type, id="x"))


def qq_private(content: str):
    data = {
        "id": "ROBOT1.0_msg",
        "content": content,
        "timestamp": "2026-07-21T08:00:00+08:00",
        "message_type": 0,
        "author": {"id": "USER", "user_openid": "USER", "username": "u"},
    }
    return Adapter.payload_to_event(
        Dispatch(opcode=0, data=data, type="C2C_MESSAGE_CREATE", id="x")
    )


AT_BOT = [_mention(BOT_OPENID, is_you=True)]
AT_OTHER = [_mention("OTHER", is_you=False)]


# ---------- 群 / 私聊 判定与标识 ----------


def test_onebot_group_event():
    event = onebot_group("hello")

    assert ac.is_message_event(event) is True
    assert ac.is_group_event(event) is True
    assert ac.is_private_event(event) is False
    assert ac.get_group_id(event) == "200001"
    assert ac.get_user_id(event) == "100001"


def test_onebot_private_event():
    event = onebot_private("hello")

    assert ac.is_group_event(event) is False
    assert ac.is_private_event(event) is True
    assert ac.get_group_id(event) is None
    assert ac.get_user_id(event) == "100001"


def test_qq_group_event_uses_openid_as_group_id():
    event = qq_group("hello")

    assert ac.is_message_event(event) is True
    assert ac.is_group_event(event) is True
    assert ac.is_private_event(event) is False
    assert ac.get_group_id(event) == GROUP_OPENID
    assert ac.get_user_id(event) == "MEMBER"


def test_qq_private_event():
    event = qq_private("hello")

    assert ac.is_group_event(event) is False
    assert ac.is_private_event(event) is True
    assert ac.get_group_id(event) is None
    assert ac.get_user_id(event) == "USER"


def test_qq_group_at_event_is_treated_as_group_event():
    """GROUP_AT_MESSAGE_CREATE 是 GroupMessageCreateEvent 的子类，应同样被识别为群消息。"""
    event = qq_group(" qqq", mentions=AT_BOT, event_type="GROUP_AT_MESSAGE_CREATE")

    assert ac.is_group_event(event) is True
    assert ac.get_group_id(event) == GROUP_OPENID


# ---------- 纯文本提取 ----------


def test_plain_text_strips_whitespace():
    assert ac.get_plain_text(onebot_group("  qqq ")) == "qqq"


def test_plain_text_of_qq_message_with_bot_mention():
    """@机器人 时 content 以 <@openid> 开头，纯文本应去掉它并 strip。"""
    assert ac.get_plain_text(qq_group(f"<@{BOT_OPENID}> qqq", mentions=AT_BOT)) == "qqq"


def test_plain_text_of_qq_message_with_bot_mention_no_space():
    assert ac.get_plain_text(qq_group(f"<@{BOT_OPENID}>qqq", mentions=AT_BOT)) == "qqq"


def test_plain_text_of_qq_message_mentioning_someone_else():
    assert ac.get_plain_text(qq_group("<@OTHER> qqq", mentions=AT_OTHER)) == "qqq"


def test_plain_text_of_empty_qq_message_is_empty():
    assert ac.get_plain_text(qq_group(" ")) == ""


# ---------- fullmatch_rule ----------


async def test_fullmatch_rule_matches_across_adapters():
    rule = ac.fullmatch_rule("qqq", ignorecase=True)

    assert await rule(onebot_group("  qqq ")) is True
    assert await rule(onebot_private("QQQ")) is True
    assert await rule(qq_group("qqq")) is True
    assert await rule(qq_group(f"<@{BOT_OPENID}> qqq", mentions=AT_BOT)) is True
    assert await rule(qq_private("qqq")) is True


async def test_fullmatch_rule_rejects_other_text():
    rule = ac.fullmatch_rule("qqq", ignorecase=True)

    assert await rule(onebot_group("hello")) is False
    assert await rule(qq_group("hello")) is False
    assert await rule(qq_private("hello")) is False
    assert await rule(qq_group(" ")) is False


async def test_fullmatch_rule_is_case_sensitive_without_ignorecase():
    rule = ac.fullmatch_rule("qqq")

    assert await rule(qq_group("qqq")) is True
    assert await rule(qq_group("QQQ")) is False


# ---------- 非消息事件必须安全 ----------


class FakeNotice(BaseEvent):
    """get_message 会抛异常的非消息事件。"""

    def get_type(self) -> str:
        return "notice"

    def get_event_name(self) -> str:
        return "fake_notice"

    def get_event_description(self) -> str:
        return "fake"

    def get_message(self) -> Message:
        raise ValueError("Event has no message!")

    def get_user_id(self) -> str:
        return "999"

    def get_session_id(self) -> str:
        return "fake"

    def is_tome(self) -> bool:
        return False


def test_non_message_events_are_safe():
    """QQ 的通知事件同样继承自 qq.Event，不能被当成消息事件，否则取文本会抛异常。"""
    qq_notice = Adapter.payload_to_event(
        Dispatch(
            opcode=0,
            type="GROUP_MEMBER_REMOVE",
            id="n",
            data={
                "timestamp": "2026-07-21T08:00:00+08:00",
                "group_openid": GROUP_OPENID,
                "member_openid": "MEMBER",
            },
        )
    )
    assert isinstance(qq_notice, GroupMemberRemoveEvent)

    for event in (qq_notice, FakeNotice()):
        assert ac.is_message_event(event) is False
        assert ac.is_group_event(event) is False
        assert ac.is_private_event(event) is False
        assert ac.get_group_id(event) is None
        assert ac.get_user_id(event) is None
        assert ac.get_plain_text(event) == ""


async def test_fullmatch_rule_is_safe_on_non_message_event():
    rule = ac.fullmatch_rule("qqq")

    assert await rule(FakeNotice()) is False
