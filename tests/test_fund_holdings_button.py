"""测试 fund 插件的「十大重仓股」按钮：基金回复挂按钮、点击回调、冷却与分群权限。

QQ 消息发出后不能编辑，「默认不展示、点了才展示」做成回调按钮 + 被动回复一条新消息。
"""

from unittest.mock import AsyncMock, patch

import pytest
from nonebot.adapters.qq import Bot as QQBot, MessageSegment
from nonebot.adapters.qq.exception import ActionFailed
from nonebot.drivers import Request, Response
from nonebug import App

from tests import qq_event_helpers as qh

_FUND_INFO = "东吴移动互联混合C\n代码: 002170\n\n阶段收益:\n近1月: 5.20%"
_FUND_MARKDOWN = MessageSegment.markdown(
    "**东吴移动互联混合C**\n\n代码: 002170\n\n**阶段收益:**\n\n近1月: 5.20%"
)
_HOLDINGS_TEXT = "十大重仓股 (2025年3季度)\n\n1. 贵州茅台(600519) 9.50%"
_HOLDINGS_MARKDOWN = MessageSegment.markdown(
    "**002170 十大重仓股 (2025年3季度)**\n\n1. 贵州茅台(600519) 9.50%"
)


def _action_failed(code: int, message: str) -> ActionFailed:
    """构造一个与线上一致的 ActionFailed（平台返回业务错误码）。"""
    body = f'{{"code": {code}, "message": "{message}"}}'.encode()
    request = Request("POST", "https://api.sgroup.qq.com/v2/groups/x/messages")
    return ActionFailed(Response(400, content=body, request=request))


def _bot(ctx):
    return ctx.create_bot(base=QQBot, self_id=qh.BOT_APP_ID, bot_info=qh.bot_info())


def _with_button(code: str = "002170"):
    from src.plugins.fund import build_holdings_keyboard

    return _FUND_MARKDOWN + MessageSegment.keyboard(build_holdings_keyboard(code))


@pytest.fixture(autouse=True)
def _reset_holdings_cooldown():
    from src.plugins import fund

    fund._holdings_last_click.clear()
    yield
    fund._holdings_last_click.clear()


# ---------- 基金回复挂按钮 ----------


def test_holdings_keyboard_is_callback_button_open_to_everyone():
    from src.plugins.fund import build_holdings_keyboard

    keyboard = build_holdings_keyboard("002170").model_dump(exclude_none=True)
    button = keyboard["content"]["rows"][0]["buttons"][0]

    assert button["render_data"]["label"] == "十大重仓股"
    assert button["action"]["type"] == 1  # 回调按钮，点击推送 INTERACTION_CREATE
    assert button["action"]["permission"]["type"] == 2  # 所有人可点
    assert button["action"]["data"] == "fund_holdings:002170"


async def test_off_market_fund_reply_carries_holdings_button(app: App):
    """场外基金默认不附持仓，改为在回复下挂一个「十大重仓股」回调按钮。"""
    from src.plugins.fund import fund_query

    with patch(
        "src.plugins.fund.query_by_code_type", new=AsyncMock(return_value=(_FUND_INFO, None))
    ):
        async with app.test_matcher(fund_query) as ctx:
            bot = _bot(ctx)
            event = qh.make_group_event("002170")

            ctx.receive_event(bot, event)
            ctx.should_call_send(event, _with_button(), bot=bot, result=None, exception=None)


async def test_holdings_button_falls_back_to_plain_markdown_when_rejected(app: App):
    """没开通自定义按钮时平台会拒收，退回发一条不带按钮的 Markdown，而不是什么都不回。"""
    from src.plugins.fund import fund_query

    with patch(
        "src.plugins.fund.query_by_code_type", new=AsyncMock(return_value=(_FUND_INFO, None))
    ):
        async with app.test_matcher(fund_query) as ctx:
            bot = _bot(ctx)
            event = qh.make_group_event("002170")

            ctx.receive_event(bot, event)
            ctx.should_call_send(
                event,
                _with_button(),
                bot=bot,
                result=None,
                exception=_action_failed(305007, "键盘样式参数错误"),
            )
            ctx.should_call_send(event, _FUND_MARKDOWN, bot=bot, result=None, exception=None)


async def test_no_holdings_button_when_holdings_already_attached(app: App):
    """开了 fund_enable_holdings、持仓已经附在回复里时，不再挂按钮。"""
    from src.plugins.fund import fund_query

    with patch(
        "src.plugins.fund.query_by_code_type",
        new=AsyncMock(return_value=("基金A\n代码: 1", "十大重仓股\n1. X 1.00%")),
    ):
        async with app.test_matcher(fund_query) as ctx:
            bot = _bot(ctx)
            event = qh.make_group_event("002170")

            ctx.receive_event(bot, event)
            expected = MessageSegment.markdown(
                "**基金A**\n\n代码: 1\n\n**十大重仓股**\n\n1. X 1.00%"
            )
            ctx.should_call_send(event, expected, bot=bot, result=None, exception=None)


async def test_no_holdings_button_when_disabled_in_config(app: App):
    from src.plugins.fund import fund_query
    from src.plugins.fund.config import Config

    with (
        patch(
            "src.plugins.fund.query_by_code_type", new=AsyncMock(return_value=(_FUND_INFO, None))
        ),
        patch(
            "src.plugins.fund.get_plugin_config_cached",
            return_value=Config(fund_holdings_button=False),
        ),
    ):
        async with app.test_matcher(fund_query) as ctx:
            bot = _bot(ctx)
            event = qh.make_group_event("002170")

            ctx.receive_event(bot, event)
            ctx.should_call_send(event, _FUND_MARKDOWN, bot=bot, result=None, exception=None)


# ---------- 点击回调 ----------


@pytest.mark.parametrize("group_openid", [qh.GROUP_OPENID, None], ids=["group", "c2c"])
async def test_holdings_button_click_acks_then_replies(app: App, group_openid: str | None):
    """点击按钮：先应答互动（否则客户端一直转圈），再回一条带基金代码的持仓 Markdown。"""
    from src.plugins.fund import holdings_button

    event = qh.make_interaction_event("fund_holdings:002170", group_openid=group_openid)
    with patch(
        "src.plugins.fund.query_fund_holdings", new=AsyncMock(return_value=_HOLDINGS_TEXT)
    ) as mock_query:
        async with app.test_matcher(holdings_button) as ctx:
            bot = _bot(ctx)
            ctx.receive_event(bot, event)
            ctx.should_call_api("put_interaction", {"interaction_id": event.id, "code": 0}, None)
            ctx.should_call_send(event, _HOLDINGS_MARKDOWN, bot=bot, result=None)

    mock_query.assert_awaited_once_with("002170")


async def test_holdings_button_repeated_click_is_throttled(app: App):
    """冷却期内同群再点同一只基金只回「操作频繁」，不再查询、不再发消息，省被动回复额度。"""
    from src.plugins.fund import holdings_button

    first = qh.make_interaction_event("fund_holdings:002170", interaction_id="i-1")
    second = qh.make_interaction_event(
        "fund_holdings:002170", interaction_id="i-2", user_openid=qh.OTHER_OPENID
    )
    with patch(
        "src.plugins.fund.query_fund_holdings", new=AsyncMock(return_value=_HOLDINGS_TEXT)
    ) as mock_query:
        async with app.test_matcher(holdings_button) as ctx:
            bot = _bot(ctx)
            ctx.receive_event(bot, first)
            ctx.should_call_api("put_interaction", {"interaction_id": "i-1", "code": 0}, None)
            ctx.should_call_send(first, _HOLDINGS_MARKDOWN, bot=bot, result=None)

        async with app.test_matcher(holdings_button) as ctx:
            bot = _bot(ctx)
            ctx.receive_event(bot, second)
            ctx.should_call_api("put_interaction", {"interaction_id": "i-2", "code": 2}, None)

    mock_query.assert_awaited_once()


async def test_holdings_button_reports_fetch_failure(app: App):
    from src.plugins.fund import holdings_button

    event = qh.make_interaction_event("fund_holdings:002170")
    with patch("src.plugins.fund.query_fund_holdings", new=AsyncMock(return_value=None)):
        async with app.test_matcher(holdings_button) as ctx:
            bot = _bot(ctx)
            ctx.receive_event(bot, event)
            ctx.should_call_api("put_interaction", {"interaction_id": event.id, "code": 0}, None)
            ctx.should_call_send(
                event, "暂时获取不到 002170 的十大重仓股，请稍后再试", bot=bot, result=None
            )


@pytest.mark.parametrize(
    "button_data",
    ["other_plugin:1", "fund_holdings:510300", "fund_holdings:abc", ""],
)
async def test_holdings_button_ignores_foreign_or_invalid_data(app: App, button_data: str):
    """别的插件的按钮、非场外基金代码、乱填的 data 都不处理。"""
    from src.plugins.fund import holdings_button

    async with app.test_matcher(holdings_button) as ctx:
        ctx.receive_event(_bot(ctx), qh.make_interaction_event(button_data))
        ctx.should_not_pass_rule()


async def test_holdings_button_respects_group_blacklist(app: App):
    """群里的按钮同样受分群黑/白名单约束。"""
    from src.plugins.fund import holdings_button
    from src.plugins.fund.config import Config

    config = Config(fund_group_mode="blacklist", fund_group_blacklist=[qh.GROUP_OPENID])
    with patch("src.plugins.fund.runtime._cached_plugin_config", config):
        async with app.test_matcher(holdings_button) as ctx:
            ctx.receive_event(_bot(ctx), qh.make_interaction_event("fund_holdings:002170"))
            ctx.should_not_pass_rule()


def test_holdings_markdown_keeps_code_already_in_title():
    from src.plugins.fund import build_holdings_markdown

    assert build_holdings_markdown("002170", "基金 002170\n暂无持仓数据") == (
        "**基金 002170**\n\n暂无持仓数据"
    )
