"""qq_helpers 的单元测试。

事件构造方式与真机验证时抓到的 QQ 官方事件结构保持一致：群消息统一是
GROUP_MESSAGE_CREATE、@机器人 时 content 带 <@openid>、群标识是 32 位 openid 字符串。

注意 ``payload_to_event`` 只做模型解析，不会像线上那样经过 ``bot._check_at_me``
去掉开头的 @机器人 段；需要模拟线上链路的用例用 :func:`qq_group_received`。
"""

from nonebot.adapters import Event as BaseEvent
from nonebot.adapters.qq import Adapter, GroupMemberRemoveEvent
from nonebot.adapters.qq.bot import _check_at_me
from nonebot.adapters.qq.models import Dispatch

from src.plugins import qq_helpers as h
from tests import qq_event_helpers as qh

GROUP_OPENID = qh.GROUP_OPENID
USER_OPENID = qh.USER_OPENID
OTHER_OPENID = qh.OTHER_OPENID
BOT_OPENID = qh.BOT_OPENID


def qq_group(
    content: str,
    *,
    mentions: list[dict] | None = None,
    event_type: str = "GROUP_MESSAGE_CREATE",
):
    """构造未经 _check_at_me 处理的原始群消息事件。"""
    data: dict = {
        "id": "ROBOT1.0_msg",
        "content": content,
        "timestamp": "2026-12-04T20:00:00+08:00",
        "message_type": 0,
        "author": {
            "id": USER_OPENID,
            "member_openid": USER_OPENID,
            "member_role": "admin",
            "username": "张三",
            "bot": False,
        },
        "group_id": GROUP_OPENID,
        "group_openid": GROUP_OPENID,
    }
    if mentions is not None:
        data["mentions"] = mentions
    return Adapter.payload_to_event(Dispatch(opcode=0, data=data, type=event_type, id="x"))


class _SelfInfo:
    id = BOT_OPENID


def qq_group_received(content: str, *, mentions: list[dict] | None = None):
    """构造经过 _check_at_me 处理的群消息事件，即 matcher 规则线上实际拿到的样子。"""
    event = qq_group(content, mentions=mentions)
    bot = qh.make_bot()
    bot._self_info = _SelfInfo()  # pyright: ignore[reportAttributeAccessIssue]
    _check_at_me(bot, event)  # pyright: ignore[reportArgumentType]
    return event


def qq_private(content: str):
    return Adapter.payload_to_event(
        Dispatch(
            opcode=0,
            type="C2C_MESSAGE_CREATE",
            id="x",
            data={
                "id": "ROBOT1.0_msg",
                "content": content,
                "timestamp": "2026-12-04T20:00:00+08:00",
                "message_type": 0,
                "author": {
                    "id": qh.PRIVATE_OPENID,
                    "user_openid": qh.PRIVATE_OPENID,
                    "username": "张三",
                },
            },
        )
    )


AT_BOT = qh.at_bot()
AT_OTHER = [qh.mention(OTHER_OPENID, "李四")]


# ---------- 群 / 用户标识 ----------


def test_group_event_identifiers():
    event = qq_group("hello")

    assert h.get_group_id(event) == GROUP_OPENID
    assert h.get_user_id(event) == USER_OPENID


def test_private_event_identifiers():
    event = qq_private("hello")

    assert h.get_group_id(event) is None
    assert h.get_user_id(event) == qh.PRIVATE_OPENID


def test_group_at_event_is_treated_as_group_event():
    """GROUP_AT_MESSAGE_CREATE 是 GroupMessageCreateEvent 的子类，同样能取到群标识。"""
    event = qq_group(" qqq", event_type="GROUP_AT_MESSAGE_CREATE")

    assert h.get_group_id(event) == GROUP_OPENID


def test_interaction_event_group_id():
    """群里点按钮的互动事件取得到所在群，单聊点按钮返回 None——分群名单靠它对按钮生效。"""
    assert h.get_group_id(qh.make_interaction_event("x")) == GROUP_OPENID
    assert h.get_group_id(qh.make_interaction_event("x", group_openid=None)) is None


# ---------- 纯文本提取 ----------


def test_plain_text_strips_whitespace():
    assert h.get_plain_text(qq_group("  qqq ")) == "qqq"


def test_plain_text_with_bot_mention():
    assert h.get_plain_text(qq_group(f"<@{BOT_OPENID}> qqq", mentions=AT_BOT)) == "qqq"


def test_plain_text_with_bot_mention_no_space():
    assert h.get_plain_text(qq_group(f"<@{BOT_OPENID}>qqq", mentions=AT_BOT)) == "qqq"


def test_plain_text_mentioning_someone_else():
    assert h.get_plain_text(qq_group(f"<@{OTHER_OPENID}> qqq", mentions=AT_OTHER)) == "qqq"


def test_plain_text_of_empty_message_is_empty():
    assert h.get_plain_text(qq_group(" ")) == ""


# ---------- @ 对象提取 ----------


def test_mention_names_single():
    event = qq_group(f"昵称 老王 <@{OTHER_OPENID}>", mentions=AT_OTHER)

    assert h.get_mention_names(event) == {OTHER_OPENID: "李四"}


def test_mention_names_multiple_deduped_in_order():
    third = "C3D4E5F6A7B8C3D4E5F6A7B8C3D4E5F6"
    mentions = [
        qh.mention(OTHER_OPENID, "李四"),
        qh.mention(third, "王五"),
        qh.mention(OTHER_OPENID, "李四"),
    ]
    event = qq_group(f"集合 朋友 <@{OTHER_OPENID}> <@{third}> <@{OTHER_OPENID}>", mentions=mentions)

    assert list(h.get_mention_names(event).items()) == [(OTHER_OPENID, "李四"), (third, "王五")]


def test_mention_names_empty_when_no_mention():
    assert h.get_mention_names(qq_group("集合列表")) == {}


def test_mention_names_excludes_bot_after_at_me_check():
    """线上链路里开头的 @机器人 段已被适配器移除，不会被当成「被 @ 的群员」。"""
    mentions = [*AT_BOT, qh.mention(OTHER_OPENID, "李四")]
    event = qq_group_received(f"<@{BOT_OPENID}> 昵称 老王 <@{OTHER_OPENID}>", mentions=mentions)

    assert h.get_mention_names(event) == {OTHER_OPENID: "李四"}


# ---------- fullmatch_rule ----------


async def test_fullmatch_rule_matches():
    rule = h.fullmatch_rule("qqq", ignorecase=True)

    assert await rule(qq_group("  qqq ")) is True
    assert await rule(qq_group("qqq")) is True
    assert await rule(qq_group(f"<@{BOT_OPENID}> qqq", mentions=AT_BOT)) is True
    assert await rule(qq_private("QQQ")) is True


async def test_fullmatch_rule_matches_trailing_bot_mention():
    """@机器人 放在末尾时纯文本是 "qqq "，自带 FullmatchRule 会失配，这条规则要能匹配。"""
    rule = h.fullmatch_rule("qqq")
    event = qq_group_received(f"qqq <@{BOT_OPENID}>", mentions=AT_BOT)

    assert event.get_plaintext() == "qqq "
    assert await rule(event) is True


async def test_fullmatch_rule_rejects_other_text():
    rule = h.fullmatch_rule("qqq", ignorecase=True)

    assert await rule(qq_group("hello")) is False
    assert await rule(qq_private("hello")) is False
    assert await rule(qq_group(" ")) is False


async def test_fullmatch_rule_is_case_sensitive_without_ignorecase():
    rule = h.fullmatch_rule("qqq")

    assert await rule(qq_group("qqq")) is True
    assert await rule(qq_group("QQQ")) is False


# ---------- regex_rule ----------


async def test_regex_rule_matches_on_plain_text_and_stores_match():
    rule = h.regex_rule(r"^(\d{6})$")
    state: dict = {}

    assert await rule(qq_group("002170"), state) is True
    assert state["_matched"].group(1) == "002170"

    state.clear()
    assert await rule(qq_group(f"<@{BOT_OPENID}> 002170", mentions=AT_BOT), state) is True
    assert state["_matched"].group(0) == "002170"


async def test_regex_rule_matches_trailing_bot_mention():
    """@机器人 放在末尾时自带 RegexRule 的 ^...$ 会因尾随空格失配，这条规则要能匹配。"""
    rule = h.regex_rule(r"^(\d{6})$")
    state: dict = {}
    event = qq_group_received(f"002170 <@{BOT_OPENID}>", mentions=AT_BOT)

    assert await rule(event, state) is True
    assert state["_matched"].group(1) == "002170"


async def test_regex_rule_honours_flags():
    rule = h.regex_rule(r"abc", 2)  # re.IGNORECASE == 2
    state: dict = {}

    assert await rule(qq_group("xxABCxx"), state) is True
    assert state["_matched"].group(0) == "ABC"


async def test_regex_rule_rejects_non_match():
    rule = h.regex_rule(r"^(金价走势|金价趋势)\s*(.*)$")
    state: dict = {}

    assert await rule(qq_group("金价"), state) is False
    assert "_matched" not in state
    assert await rule(qq_group(" "), state) is False


# ---------- 非消息事件必须安全 ----------


class FakeNotice(BaseEvent):
    """get_message 会抛异常的非消息事件。"""

    def get_type(self) -> str:
        return "notice"

    def get_event_name(self) -> str:
        return "fake_notice"

    def get_event_description(self) -> str:
        return "fake"

    def get_message(self):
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
                "timestamp": "2026-12-04T20:00:00+08:00",
                "group_openid": GROUP_OPENID,
                "member_openid": OTHER_OPENID,
            },
        )
    )
    assert isinstance(qq_notice, GroupMemberRemoveEvent)

    for event in (qq_notice, FakeNotice()):
        assert h.get_group_id(event) is None
        assert h.get_user_id(event) is None
        assert h.get_plain_text(event) == ""
        assert h.get_mention_names(event) == {}


async def test_rules_are_safe_on_non_message_event():
    assert await h.fullmatch_rule("qqq")(FakeNotice()) is False
    assert await h.regex_rule("qqq")(FakeNotice(), {}) is False
