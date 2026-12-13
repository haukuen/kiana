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


def _minute_payload(pandata: object = "") -> dict:
    """构造腾讯分时接口返回（qt 字段位置同 qt.gtimg.cn）"""
    fields = ["delay", "纳指100ETF-Invesco", "QQQ.OQ", "640.57", "632.60", "633.65"]
    fields += ["0"] * 24
    fields += ["2026-12-11 16:00:02", "7.97", "1.26", "645.28", "631.68", "USD"]
    return {
        "code": 0,
        "data": {
            "usQQQ.OQ": {
                "data": {"data": ["1600 640.57 54955567"], "date": "20261211"},
                "qt": {"usQQQ.OQ": fields, "v_usDJI": ["200", "道琼斯"]},
                "pandata": pandata,
            }
        },
    }


_AFTER_HOURS = {
    "last": "642.32",
    "pct": "0.27",
    "netchange": "1.75",
    "time": "2026-12-11 20:01:00",
    "tag": "after",
}


def test_parse_tencent_minute_regular_session():
    """常规时段：没有盘外行情。"""
    from src.plugins.qqq import _parse_tencent_minute

    quote = _parse_tencent_minute(_minute_payload())

    assert quote is not None
    assert quote.name == "纳斯达克100ETF", "显示名应统一为纳斯达克100ETF"
    assert (quote.price, quote.change, quote.percent, quote.prev_close) == (
        640.57,
        7.97,
        1.26,
        632.60,
    )
    assert quote.ext_label is None
    assert quote.format_message() == "640.57（+1.26%）"


def test_parse_tencent_minute_after_hours():
    """盘后：常规时段报价停在收盘价，盘后最新价从 pandata 取（2026-12-11 实测数据）。"""
    from src.plugins.qqq import _parse_tencent_minute

    quote = _parse_tencent_minute(_minute_payload(_AFTER_HOURS))

    assert quote is not None
    assert (quote.ext_label, quote.ext_price, quote.ext_percent) == ("盘后", 642.32, 0.27)
    assert quote.format_message() == "640.57（+1.26%） 盘后 642.32（+0.27%）"


def test_parse_tencent_minute_pre_market():
    from src.plugins.qqq import _parse_tencent_minute

    pre = {"last": "638.10", "pct": "-0.38", "time": "2026-12-14 08:30:00", "tag": "pre"}
    quote = _parse_tencent_minute(_minute_payload(pre))

    assert quote is not None
    assert quote.format_message() == "640.57（+1.26%） 盘前 638.10（-0.38%）"


@pytest.mark.parametrize(
    "pandata",
    [
        # 比常规时段报价旧：开盘后 pandata 还留着上一时段的数据，不能显示
        {**_AFTER_HOURS, "time": "2026-12-11 15:59:00"},
        {**_AFTER_HOURS, "tag": "unknown"},
        {**_AFTER_HOURS, "last": "0"},
        {**_AFTER_HOURS, "last": "--"},
        {"tag": "after"},
        [],
        None,
    ],
)
def test_parse_tencent_minute_ignores_stale_or_bad_extended(pandata):
    from src.plugins.qqq import _parse_tencent_minute

    quote = _parse_tencent_minute(_minute_payload(pandata))

    assert quote is not None
    assert quote.ext_label is None


def test_parse_tencent_minute_unknown_symbol():
    from src.plugins.qqq import _parse_tencent_minute

    assert _parse_tencent_minute({"code": 0, "data": {}}) is None
    payload = _minute_payload()
    payload["data"]["usQQQ.OQ"]["qt"]["usQQQ.OQ"] = []
    assert _parse_tencent_minute(payload) is None


@pytest.mark.asyncio
async def test_fetch_qqq_quote_ignores_env_proxy():
    """国内接口直连，不读 HTTPS_PROXY。"""
    from unittest.mock import AsyncMock, MagicMock, patch

    from src.plugins.qqq import TENCENT_MINUTE_URL, fetch_qqq_quote

    response = MagicMock()
    response.json.return_value = _minute_payload(_AFTER_HOURS)
    client = AsyncMock()
    client.get.return_value = response
    client.__aenter__.return_value = client
    with patch("src.plugins.qqq.httpx.AsyncClient", return_value=client) as client_cls:
        quote = await fetch_qqq_quote()

    assert quote is not None
    assert client_cls.call_args.kwargs["trust_env"] is False
    assert client.get.call_args.args[0] == TENCENT_MINUTE_URL
    assert client.get.call_args.kwargs["params"] == {"code": "usQQQ.OQ"}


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
