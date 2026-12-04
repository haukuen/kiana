from datetime import datetime

import pytest
from nonebot.adapters.onebot.v11 import Bot, GroupMessageEvent, Message
from nonebot.adapters.onebot.v11.event import Sender
from nonebot.adapters.qq import Adapter as QQAdapter
from nonebot.adapters.qq import Bot as QQBot
from nonebot.adapters.qq import C2CMessageCreateEvent as QQC2CMessageCreateEvent
from nonebot.adapters.qq import GroupMessageCreateEvent as QQGroupMessageCreateEvent
from nonebot.adapters.qq.config import BotInfo as QQBotInfo
from nonebot.adapters.qq.models import Dispatch
from nonebug import App


def create_group_event(message: str, group_id: int = 123456, user_id: int = 111111) -> GroupMessageEvent:
    """创建群消息事件"""
    return GroupMessageEvent(
        time=int(datetime.now().timestamp()),
        self_id=987654321,
        post_type="message",
        sub_type="normal",
        user_id=user_id,
        message_type="group",
        group_id=group_id,
        message_id=1,
        message=Message(message),
        original_message=Message(message),
        raw_message=message,
        font=0,
        sender=Sender(user_id=user_id, nickname="测试用户", card="", role="member"),
    )


@pytest.mark.asyncio
async def test_qqq_matcher_rule_matches(app: App):
    """测试 qqq matcher 的规则能匹配 'qqq' 消息"""
    from src.plugins.qqq import qqq

    async with app.test_api() as ctx:
        bot = ctx.create_bot(base=Bot, self_id="987654321")
        event = create_group_event("qqq")

        result = await qqq.rule(bot, event, {})
        assert result is True, "qqq 消息应该匹配 qqq matcher 规则"


@pytest.mark.asyncio
async def test_qqq_matcher_rule_not_matches(app: App):
    """测试 qqq matcher 的规则不匹配其他消息"""
    from src.plugins.qqq import qqq

    async with app.test_matcher(qqq) as ctx:
        bot = ctx.create_bot(base=Bot, self_id="987654321")
        event = create_group_event("hello")

        ctx.receive_event(bot, event)
        ctx.should_not_pass_rule()


# ---------- QQ 官方适配器 ----------

QQ_BOT_OPENID = "E72D2BB8EA2DF36A0F5B86B76B12464C"
QQ_GROUP_OPENID = "8801E068A85FA4E410716B0ED0715DC0"


def create_qq_group_event(
    content: str,
    *,
    mentions: list[dict] | None = None,
    group_openid: str = QQ_GROUP_OPENID,
) -> QQGroupMessageCreateEvent:
    """按真机抓到的事件结构创建 QQ 官方群消息事件"""
    data: dict = {
        "id": "ROBOT1.0_msg",
        "content": content,
        "timestamp": "2026-07-21T08:00:00+08:00",
        "message_type": 0,
        "author": {
            "id": "MEMBER",
            "member_openid": "MEMBER",
            "member_role": "member",
            "username": "测试用户",
            "bot": False,
        },
        "group_id": group_openid,
        "group_openid": group_openid,
    }
    if mentions:
        data["mentions"] = mentions
    event = QQAdapter.payload_to_event(
        Dispatch(opcode=0, data=data, type="GROUP_MESSAGE_CREATE", id="x")
    )
    assert isinstance(event, QQGroupMessageCreateEvent)
    return event


def create_qq_private_event(content: str) -> QQC2CMessageCreateEvent:
    """创建 QQ 官方单聊消息事件"""
    event = QQAdapter.payload_to_event(
        Dispatch(
            opcode=0,
            type="C2C_MESSAGE_CREATE",
            id="x",
            data={
                "id": "ROBOT1.0_msg",
                "content": content,
                "timestamp": "2026-07-21T08:00:00+08:00",
                "message_type": 0,
                "author": {"id": "USER", "user_openid": "USER", "username": "测试用户"},
            },
        )
    )
    assert isinstance(event, QQC2CMessageCreateEvent)
    return event


def _at_bot() -> list[dict]:
    return [
        {
            "scope": "single",
            "bot": True,
            "id": QQ_BOT_OPENID,
            "is_you": True,
            "member_openid": QQ_BOT_OPENID,
            "member_role": "member",
            "username": "机器人",
        }
    ]


def _qq_bot_info() -> QQBotInfo:
    """QQ 适配器的 Bot 构造函数要求传入 bot_info（NoneBot 的 create_bot 不提供）。"""
    return QQBotInfo(id="1906614569", token="", secret="test-secret")


@pytest.mark.asyncio
async def test_qqq_rule_matches_qq_group_message(app: App):
    """测试 QQ 官方群消息：不 @机器人 直接发 qqq 能匹配"""
    from src.plugins.qqq import qqq

    async with app.test_api() as ctx:
        bot = ctx.create_bot(base=QQBot, self_id="1906614569", bot_info=_qq_bot_info())
        result = await qqq.rule(bot, create_qq_group_event("qqq"), {})

        assert result is True, "QQ 群消息 qqq 应该匹配规则"


@pytest.mark.asyncio
async def test_qqq_rule_matches_qq_group_message_with_bot_mention(app: App):
    """测试 QQ 官方群消息：@机器人 后发 qqq 也能匹配（原生 on_fullmatch 会因前导空格失配）"""
    from src.plugins.qqq import qqq

    async with app.test_api() as ctx:
        bot = ctx.create_bot(base=QQBot, self_id="1906614569", bot_info=_qq_bot_info())
        event = create_qq_group_event(f"<@{QQ_BOT_OPENID}> qqq", mentions=_at_bot())

        result = await qqq.rule(bot, event, {})

        assert result is True, "@机器人 后发 qqq 应该匹配规则"


@pytest.mark.asyncio
async def test_qqq_rule_rejects_other_qq_group_message(app: App):
    """测试 QQ 官方群消息：其他文本不匹配"""
    from src.plugins.qqq import qqq

    async with app.test_matcher(qqq) as ctx:
        bot = ctx.create_bot(
            base=QQBot, self_id="1906614569", bot_info=_qq_bot_info()
        )
        ctx.receive_event(bot, create_qq_group_event("hello"))
        ctx.should_not_pass_rule()


@pytest.mark.asyncio
async def test_qqq_handles_qq_group_message(app: App, monkeypatch: pytest.MonkeyPatch):
    """测试 QQ 官方群消息能走到 handler 并回复行情"""
    from src.plugins import qqq as qqq_plugin

    monkeypatch.setattr(
        qqq_plugin,
        "fetch_qqq_quote",
        _fake_quote,
    )
    qqq_plugin.cooldown_manager._last_call.clear()

    async with app.test_matcher(qqq_plugin.qqq) as ctx:
        bot = ctx.create_bot(base=QQBot, self_id="1906614569", bot_info=_qq_bot_info())
        event = create_qq_group_event("qqq")

        ctx.receive_event(bot, event)
        ctx.should_call_send(event, "732.07（+1.16%）", bot=bot, result=None, exception=None)


async def _fake_quote():
    from src.plugins.qqq import QQQQuote

    return QQQQuote(
        name="纳斯达克100ETF",
        price=732.07,
        change=8.37,
        percent=1.16,
        open=725.15,
        high=733.96,
        low=724.03,
        prev_close=723.70,
    )


def test_parse_tencent_quote():
    """测试腾讯行情文本解析"""
    from src.plugins.qqq import _parse_tencent_quote

    fields = ["200", "纳指100ETF-Invesco", "QQQ.OQ", "732.07", "723.70", "725.15"]
    fields += ["0"] * 23
    fields += ["", "2026-08-13 16:00:01", "8.37", "1.16", "733.96", "724.03", "USD"]
    content = f'v_usQQQ="{"~".join(fields)}";'

    quote = _parse_tencent_quote(content.encode("gbk"))
    assert quote is not None, "腾讯行情解析不应返回 None"
    assert quote.name == "纳斯达克100ETF", "显示名应统一为纳斯达克100ETF"
    assert quote.price == 732.07
    assert quote.percent == 1.16
    assert quote.change == 8.37
    assert quote.prev_close == 723.70


def test_format_message_is_compact():
    """测试输出格式为简洁的 净值（涨幅）"""
    from src.plugins.qqq import QQQQuote

    quote = QQQQuote(
        name="纳斯达克100ETF",
        price=732.07,
        change=8.37,
        percent=1.16,
        open=725.15,
        high=733.96,
        low=724.03,
        prev_close=723.70,
    )
    assert quote.format_message() == "732.07（+1.16%）"


@pytest.mark.asyncio
async def test_fetch_qqq_quote_returns_valid_data():
    """测试获取 QQQ 行情函数能返回有效数据"""
    from src.plugins.qqq import fetch_qqq_quote

    quote = await fetch_qqq_quote()
    assert quote is not None, "QQQ 行情获取失败"
    assert quote.price > 0, f"价格应该是正数，实际是: {quote.price}"


# ---------- 分群白/黑名单对 QQ 官方适配器同样生效 ----------


@pytest.mark.asyncio
async def test_qqq_whitelist_applies_to_qq_group_message(
    app: App, monkeypatch: pytest.MonkeyPatch
):
    """测试 QQ 官方群消息受白名单约束。

    改造前 check_group_permission 只认 OneBot 的 GroupMessageEvent，
    QQ 官方的群消息会被当成私聊一律放行，等于绕过了白/黑名单。
    """
    from src.plugins import qqq as qqq_plugin

    monkeypatch.setattr(qqq_plugin.config, "qqq_group_mode", "whitelist")
    monkeypatch.setattr(qqq_plugin.config, "qqq_group_whitelist", ["123456"])
    monkeypatch.setattr(qqq_plugin, "fetch_qqq_quote", _fake_quote)
    qqq_plugin.cooldown_manager._last_call.clear()

    async with app.test_matcher(qqq_plugin.qqq) as ctx:
        bot = ctx.create_bot(base=QQBot, self_id="1906614569", bot_info=_qq_bot_info())

        # 不在白名单的群：规则不通过
        ctx.receive_event(bot, create_qq_group_event("qqq"))
        ctx.should_not_pass_rule()

        # 在白名单的群：规则通过并回复行情
        in_whitelist = create_qq_group_event("qqq", group_openid="123456")
        ctx.receive_event(bot, in_whitelist)
        ctx.should_call_send(
            in_whitelist, "732.07（+1.16%）", bot=bot, result=None, exception=None
        )
