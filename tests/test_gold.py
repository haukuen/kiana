"""金价插件测试（QQ 官方适配器）。"""

import pytest
from nonebot.adapters.qq import Bot as QQBot
from nonebug import App

from tests import qq_event_helpers as qh


def _bot(ctx):
    return ctx.create_bot(base=QQBot, self_id=qh.BOT_APP_ID, bot_info=qh.bot_info())


@pytest.mark.asyncio
async def test_gold_rule_matches(app: App):
    """测试 gold matcher 的规则能匹配'金价'消息"""
    from src.plugins.gold import gold

    async with app.test_api() as ctx:
        result = await gold.rule(_bot(ctx), qh.make_group_event("金价"), {})

        assert result is True, "金价消息应该匹配 gold matcher 规则"


@pytest.mark.asyncio
async def test_gold_rule_matches_when_bot_is_mentioned(app: App):
    """@机器人 再发'金价'：纯文本带前导空格，fullmatch_rule 会 strip 后匹配。"""
    from src.plugins.gold import gold

    async with app.test_api() as ctx:
        event = qh.make_group_event(f"<@{qh.BOT_OPENID}> 金价", mentions=qh.at_bot())

        result = await gold.rule(_bot(ctx), event, {})

        assert result is True, "@机器人 后发金价也应该匹配"


@pytest.mark.asyncio
async def test_gold_rule_not_matches_other_text(app: App):
    """测试 gold matcher 的规则不匹配其他消息"""
    from src.plugins.gold import gold

    async with app.test_matcher(gold) as ctx:
        ctx.receive_event(_bot(ctx), qh.make_group_event("hello"))
        ctx.should_not_pass_rule()


@pytest.mark.asyncio
async def test_gold_chart_rule_matches_and_exposes_regex_group(app: App):
    """走势图规则匹配纯文本，并把分组写进 state 供 RegexGroup() 取用。"""
    from src.plugins.gold import gold_chart

    async with app.test_api() as ctx:
        state: dict = {}
        result = await gold_chart.rule(_bot(ctx), qh.make_group_event("金价走势 7天"), state)

        assert result is True
        assert state["_matched"].group(1) == "金价走势"
        assert state["_matched"].group(2) == "7天"


@pytest.mark.asyncio
async def test_gold_chart_rule_matches_when_bot_is_mentioned(app: App):
    """原生 on_regex 匹配 str(message)，@机器人 时以 <@openid> 开头会让 ^ 失配。"""
    from src.plugins.gold import gold_chart

    async with app.test_api() as ctx:
        event = qh.make_group_event(f"<@{qh.BOT_OPENID}> 金价图", mentions=qh.at_bot())

        result = await gold_chart.rule(_bot(ctx), event, {})

        assert result is True


@pytest.mark.asyncio
async def test_gold_reply_records_cooldown_per_group(app: App, monkeypatch: pytest.MonkeyPatch):
    """群聊回复金价后，冷却表按 group_openid 记录；不同群各自独立。"""
    from src.plugins import gold as gold_plugin

    other_group = "5A4B3C2D1E0F5A4B3C2D1E0F5A4B3C2D"
    monkeypatch.setattr(gold_plugin, "fetch_gold_price", _fake_price)
    gold_plugin.cooldown_manager._data.clear()

    async with app.test_matcher(gold_plugin.gold) as ctx:
        bot = _bot(ctx)

        for group_openid in (qh.GROUP_OPENID, other_group):
            event = qh.make_group_event(
                "金价", message_id=f"msg-{group_openid[:4]}", group_openid=group_openid
            )
            ctx.receive_event(bot, event)
            ctx.should_call_send(event, "1234.56", bot=bot, result=None, exception=None)

    # 冷却键是群 openid 字符串，不再是数字群号
    assert set(gold_plugin.cooldown_manager._data) == {qh.GROUP_OPENID, other_group}


def test_gold_cooldown_manager_uses_group_openid_as_key(monkeypatch: pytest.MonkeyPatch):
    """直接验证冷却判定：同一群在窗口内处于冷却，另一群不受影响，过期后恢复。"""
    from src.plugins.gold import CooldownManager

    clock = {"now": 1_000.0}
    monkeypatch.setattr("src.plugins.gold.time.time", lambda: clock["now"])
    manager = CooldownManager()

    assert manager.get_remaining_cooldown(qh.GROUP_OPENID, cooldown_time=60) == 0

    manager.update(qh.GROUP_OPENID)
    assert manager.get_remaining_cooldown(qh.GROUP_OPENID, cooldown_time=60) == 60

    # 另一个群没有记录，不受影响
    assert manager.get_remaining_cooldown("OTHER_GROUP", cooldown_time=60) == 0

    # 窗口过后恢复
    clock["now"] += 61
    assert manager.get_remaining_cooldown(qh.GROUP_OPENID, cooldown_time=60) == 0


@pytest.mark.asyncio
async def test_gold_private_reply_has_no_cooldown(app: App, monkeypatch: pytest.MonkeyPatch):
    """私聊不带冷却。"""
    from src.plugins import gold as gold_plugin

    monkeypatch.setattr(gold_plugin, "fetch_gold_price", _fake_price)
    gold_plugin.cooldown_manager._data.clear()

    async with app.test_matcher(gold_plugin.gold) as ctx:
        bot = _bot(ctx)
        event = qh.make_private_event("金价")

        ctx.receive_event(bot, event)
        ctx.should_call_send(event, "1234.56", bot=bot, result=None, exception=None)

    assert gold_plugin.cooldown_manager._data == {}


@pytest.mark.asyncio
async def test_gold_chart_sends_png_as_file_image(app: App, monkeypatch: pytest.MonkeyPatch):
    """走势图是本地 PNG 字节，必须走 file_image()（image() 只接受 URL）。"""
    from nonebot.adapters.qq import MessageSegment

    from src.plugins import gold as gold_plugin

    png = b"\x89PNG\r\n\x1a\n" + b"0" * 32
    monkeypatch.setattr(gold_plugin, "generate_chart", lambda window: png)
    monkeypatch.setattr(gold_plugin, "price_history", [1.0, 2.0])

    async with app.test_matcher(gold_plugin.gold_chart) as ctx:
        bot = _bot(ctx)
        event = qh.make_group_event("金价走势")

        ctx.receive_event(bot, event)
        ctx.should_call_send(
            event, MessageSegment.file_image(png), bot=bot, result=None, exception=None
        )


async def _fake_price():
    return 1234.56


@pytest.mark.asyncio
async def test_fetch_gold_price_returns_number():
    """测试获取金价函数能返回有效数字"""
    from src.plugins.gold import _fetch_gold_price_sync

    price = _fetch_gold_price_sync()
    print(f"\n当前金价: {price}")

    assert price is not None, "金价获取失败"
    assert isinstance(price, float), f"金价应该是 float 类型，实际是: {type(price)}"
    assert price > 0, f"金价应该是正数，实际是: {price}"


def test_gold_chart_failure_message_is_sanitized() -> None:
    """图表生成失败时不应把底层异常直接发给用户。"""
    from src.plugins.gold import get_gold_chart_failure_message

    assert get_gold_chart_failure_message() == "生成图表失败，请稍后重试"
