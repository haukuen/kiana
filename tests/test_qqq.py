"""QQQ 行情插件的测试（QQ 官方适配器）。"""

import pytest
from nonebot.adapters.qq import Bot as QQBot
from nonebug import App

from tests import qq_event_helpers as qh


@pytest.mark.asyncio
async def test_qqq_rule_matches_qq_group_message(app: App):
    """测试 QQ 官方群消息：不 @机器人 直接发 qqq 能匹配"""
    from src.plugins.qqq import qqq

    async with app.test_api() as ctx:
        bot = ctx.create_bot(base=QQBot, self_id=qh.BOT_APP_ID, bot_info=qh.bot_info())
        result = await qqq.rule(bot, qh.make_group_event("qqq"), {})

        assert result is True, "QQ 群消息 qqq 应该匹配规则"


@pytest.mark.asyncio
async def test_qqq_rule_matches_qq_group_message_with_bot_mention(app: App):
    """测试 QQ 官方群消息：@机器人 后发 qqq 也能匹配（原生 on_fullmatch 会因前导空格失配）"""
    from src.plugins.qqq import qqq

    async with app.test_api() as ctx:
        bot = ctx.create_bot(base=QQBot, self_id=qh.BOT_APP_ID, bot_info=qh.bot_info())
        event = qh.make_group_event(f"<@{qh.BOT_OPENID}> qqq", mentions=qh.at_bot())

        result = await qqq.rule(bot, event, {})

        assert result is True, "@机器人 后发 qqq 应该匹配规则"


@pytest.mark.asyncio
async def test_qqq_rule_rejects_other_qq_group_message(app: App):
    """测试 QQ 官方群消息：其他文本不匹配"""
    from src.plugins.qqq import qqq

    async with app.test_matcher(qqq) as ctx:
        bot = ctx.create_bot(base=QQBot, self_id=qh.BOT_APP_ID, bot_info=qh.bot_info())
        ctx.receive_event(bot, qh.make_group_event("hello"))
        ctx.should_not_pass_rule()


@pytest.mark.asyncio
async def test_qqq_handles_qq_group_message(app: App, monkeypatch: pytest.MonkeyPatch):
    """测试 QQ 官方群消息能走到 handler 并回复行情"""
    from src.plugins import qqq as qqq_plugin

    monkeypatch.setattr(qqq_plugin, "fetch_qqq_quote", _fake_quote)
    qqq_plugin.cooldown_manager._last_call.clear()

    async with app.test_matcher(qqq_plugin.qqq) as ctx:
        bot = ctx.create_bot(base=QQBot, self_id=qh.BOT_APP_ID, bot_info=qh.bot_info())
        event = qh.make_group_event("qqq")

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


# ---------- 分群白/黑名单 ----------


@pytest.mark.asyncio
async def test_qqq_whitelist_applies_to_qq_group_message(app: App, monkeypatch: pytest.MonkeyPatch):
    """测试 QQ 官方群消息受白名单约束，白名单里填的是 group_openid。"""
    from src.plugins import qqq as qqq_plugin

    allowed = "5A4B3C2D1E0F5A4B3C2D1E0F5A4B3C2D"
    monkeypatch.setattr(qqq_plugin.config, "qqq_group_mode", "whitelist")
    monkeypatch.setattr(qqq_plugin.config, "qqq_group_whitelist", [allowed])
    monkeypatch.setattr(qqq_plugin, "fetch_qqq_quote", _fake_quote)
    qqq_plugin.cooldown_manager._last_call.clear()

    async with app.test_matcher(qqq_plugin.qqq) as ctx:
        bot = ctx.create_bot(base=QQBot, self_id=qh.BOT_APP_ID, bot_info=qh.bot_info())

        # 不在白名单的群：规则不通过
        ctx.receive_event(bot, qh.make_group_event("qqq"))
        ctx.should_not_pass_rule()

        # 在白名单的群：规则通过并回复行情
        in_whitelist = qh.make_group_event("qqq", group_openid=allowed)
        ctx.receive_event(bot, in_whitelist)
        ctx.should_call_send(in_whitelist, "732.07（+1.16%）", bot=bot, result=None, exception=None)
