"""测试 fund 插件的 matcher 行为与 Markdown 回复（QQ 官方适配器）。"""

from unittest.mock import AsyncMock, patch

import pytest
from nonebot.adapters.qq import Bot as QQBot, MessageSegment
from nonebug import App

from tests import qq_event_helpers as qh


def _bot(ctx):
    return ctx.create_bot(base=QQBot, self_id=qh.BOT_APP_ID, bot_info=qh.bot_info())


@pytest.mark.parametrize(
    "code",
    ["002170", "510300", "000001.SZ", "600000.SH", "920029.BJ"],
)
async def test_fund_rule_matches_codes(app: App, code: str):
    """场外基金、ETF、带交易所后缀的股票（沪/深/北）都能匹配"""
    from src.plugins.fund import fund_query

    async with app.test_api() as ctx:
        result = await fund_query.rule(_bot(ctx), qh.make_group_event(code), {})

        assert result is True, f"{code} 应该匹配 fund_query 规则"


async def test_fund_rule_is_case_insensitive_for_suffix(app: App):
    from src.plugins.fund import fund_query

    async with app.test_api() as ctx:
        assert await fund_query.rule(_bot(ctx), qh.make_group_event("000001.sz"), {}) is True


async def test_fund_rule_matches_when_bot_is_mentioned(app: App):
    """@机器人 再发代码：^ 锚定的正则只有匹配纯文本才能命中。"""
    from src.plugins.fund import fund_query

    async with app.test_api() as ctx:
        event = qh.make_group_event(f"<@{qh.BOT_OPENID}> 002170", mentions=qh.at_bot())

        assert await fund_query.rule(_bot(ctx), event, {}) is True


async def test_fund_rule_rejects_other_text(app: App):
    from src.plugins.fund import fund_query

    async with app.test_matcher(fund_query) as ctx:
        ctx.receive_event(_bot(ctx), qh.make_group_event("hello world"))
        ctx.should_not_pass_rule()


# ---------- Markdown 构建 ----------
#
# QQ 的 Markdown 会把段落内的单个换行渲染成换行，所以不再「每行之间空一行」（那会把消息
# 高度翻倍），而是：小节标题加粗，条目用紧凑的列表，段落之间才空行。


def test_build_fund_markdown_boldens_title_and_groups_rows_into_lists():
    from src.plugins.fund import build_fund_markdown

    text = (
        "东吴移动互联混合C\n代码: 002170\n\n最近交易日收益:\n2024-01-03: +1.20%\n2024-01-02: -0.30%"
    )

    assert build_fund_markdown(text, None) == (
        "**东吴移动互联混合C**\n\n"
        "代码: 002170\n\n"
        "**最近交易日收益:**\n\n"
        "- 2024-01-03: +1.20%\n"
        "- 2024-01-02: -0.30%"
    )


def test_build_fund_markdown_is_far_shorter_than_blank_line_per_row():
    """刷屏问题的回归：渲染行数不能随内容行数翻倍。"""
    from src.plugins.fund import build_fund_markdown

    rows = "\n".join(f"2024-01-{d:02d}: +1.00%" for d in range(1, 11))
    result = build_fund_markdown(f"基金A\n\n最近交易日收益:\n{rows}", None)

    content_rows = 10 + 2  # 10 条收益 + 标题 + 小节标题
    assert len(result.splitlines()) <= content_rows + 4  # 只多出段落之间的几个空行


def test_build_fund_markdown_joins_info_and_holdings():
    """持仓段作为第二个 section，与信息段之间用空行分隔；自带序号的行不再加圆点。"""
    from src.plugins.fund import build_fund_markdown

    result = build_fund_markdown(
        "基金A\n代码: 000001",
        "十大重仓股 (2024Q4)\n1. 贵州茅台(600519) 9.50%\n2. 腾讯控股(00700) 8.10%",
    )

    assert result == (
        "**基金A**\n\n"
        "代码: 000001\n\n"
        "**十大重仓股 (2024Q4)**\n\n"
        "1. 贵州茅台(600519) 9.50%\n"
        "2. 腾讯控股(00700) 8.10%"
    )


def test_build_fund_markdown_single_item_has_no_bullet():
    """只有一项时不加列表标记，单独一个圆点很突兀。"""
    from src.plugins.fund import build_fund_markdown

    assert build_fund_markdown("基金A\n代码: 1", None) == "**基金A**\n\n代码: 1"


def test_build_fund_markdown_quote_overview_is_a_list():
    """行情概览（最新价/涨跌幅/成交量…）是多行，排成列表。"""
    from src.plugins.fund import build_fund_markdown

    result = build_fund_markdown(
        "沪深300ETF\n代码: 510300\n最新价: 4.012\n涨跌幅: +0.85% (+0.034)", None
    )

    assert result == (
        "**沪深300ETF**\n\n- 代码: 510300\n- 最新价: 4.012\n- 涨跌幅: +0.85% (+0.034)"
    )


def test_build_fund_markdown_title_replaces_chars_that_break_bold():
    """基金名里的 ``*`` / ``_`` / ``~`` 会破坏 ``**...**`` 结构，替换成全角；正文不转义。

    QQ 的 Markdown 不支持反斜杠转义（``\\+`` 会原样显示），所以不能靠 ``\\`` 。
    """
    from src.plugins.fund import build_fund_markdown

    result = build_fund_markdown("易方达(蓝筹精选)*A_1\n2024-01-03: +1.20% (1.00)", None)

    assert result == "**易方达(蓝筹精选)＊A＿1**\n\n2024-01-03: +1.20% (1.00)"


def test_build_fund_markdown_leaves_body_punctuation_alone():
    """正文里的日期、涨跌符号、括号都是我们自己格式化的，原样保留、不加反斜杠。"""
    from src.plugins.fund import build_fund_markdown

    body = "2024-01-03: +1.20% (1.234)\n2024-01-02: -0.30% (1.200)"
    result = build_fund_markdown(f"基金A\n\n最近交易日涨跌:\n{body}", None)

    assert result == (
        "**基金A**\n\n**最近交易日涨跌:**\n\n- 2024-01-03: +1.20% (1.234)\n- 2024-01-02: -0.30% (1.200)"
    )
    assert "\\" not in result


def test_build_fund_markdown_drops_blank_lines():
    from src.plugins.fund import build_fund_markdown

    assert build_fund_markdown("基金A\n\n\n\n代码: 1", None) == "**基金A**\n\n代码: 1"


def test_build_fund_markdown_handles_bodyless_section():
    """只有标题没有正文时不留悬空的标记。"""
    from src.plugins.fund import build_fund_markdown

    assert build_fund_markdown("基金 000000", None) == "**基金 000000**"


# ---------- 默认显示天数 ----------


def test_default_display_recent_days_is_five():
    """刷屏问题的一部分：默认从 7 天改成 5 天。两处默认值必须一致，
    否则 NoneBot 未初始化时 formatters 会退回另一个值。"""
    from src.plugins.fund.config import Config
    from src.plugins.fund.formatters import DEFAULT_DISPLAY_RECENT_DAYS

    assert Config().fund_display_recent_days == 5
    assert DEFAULT_DISPLAY_RECENT_DAYS == 5


# ---------- 十大重仓股默认关闭 ----------


async def test_holdings_are_not_fetched_by_default():
    """十大重仓股默认不显示，而且连持仓接口都不请求（省一次网络往返）。"""
    from src.plugins.fund import queries

    def fake_config(name: str, default: bool) -> bool:
        # 只有 holdings 开关是关的；其余（如 fund_enable_off_market）必须保持开启，
        # 否则函数在第一道检查就返回，测不到持仓分支
        return False if name == "fund_enable_holdings" else default

    fund_ok = {"success": True, "basic_info": None}
    with (
        patch("src.plugins.fund.queries.get_fund_data", new=AsyncMock(return_value=fund_ok)),
        patch("src.plugins.fund.queries.format_fund_info", return_value="基金信息"),
        patch("src.plugins.fund.queries.get_fund_holdings", new=AsyncMock()) as mock_holdings,
        patch.object(queries, "_get_config_value", side_effect=fake_config),
    ):
        info_text, holdings_text = await queries._query_off_market_fund("002170")

    assert info_text == "基金信息"
    assert holdings_text is None
    mock_holdings.assert_not_awaited()


async def test_holdings_are_fetched_when_enabled():
    from src.plugins.fund import queries

    def fake_config(name: str, default: bool) -> bool:
        return True if name == "fund_enable_holdings" else default

    fund_ok = {"success": True, "basic_info": None}
    holdings_ok = {"success": True}
    with (
        patch("src.plugins.fund.queries.get_fund_data", new=AsyncMock(return_value=fund_ok)),
        patch("src.plugins.fund.queries.format_fund_info", return_value="基金信息"),
        patch(
            "src.plugins.fund.queries.get_fund_holdings", new=AsyncMock(return_value=holdings_ok)
        ),
        patch(
            "src.plugins.fund.queries.format_fund_holdings", return_value="十大重仓股"
        ) as mock_fmt,
        patch.object(queries, "_get_config_value", side_effect=fake_config),
    ):
        info_text, holdings_text = await queries._query_off_market_fund("002170")

    assert (info_text, holdings_text) == ("基金信息", "十大重仓股")
    mock_fmt.assert_called_once()


def test_holdings_default_is_off_in_config():
    from src.plugins.fund.config import Config

    assert Config().fund_enable_holdings is False


# ---------- handler ----------


_FUND_INFO = "东吴移动互联混合C\n代码: 002170\n\n阶段收益:\n近1月: 5.20%"
_FUND_MARKDOWN = MessageSegment.markdown(
    "**东吴移动互联混合C**\n\n代码: 002170\n\n**阶段收益:**\n\n近1月: 5.20%"
)


async def test_fund_handler_sends_markdown(app: App):
    """回复是一条 Markdown 消息（替代原来的合并转发）。非场外基金不挂按钮。"""
    from src.plugins.fund import fund_query

    with patch(
        "src.plugins.fund.query_by_code_type", new=AsyncMock(return_value=(_FUND_INFO, None))
    ):
        async with app.test_matcher(fund_query) as ctx:
            bot = _bot(ctx)
            event = qh.make_group_event("510300")

            ctx.receive_event(bot, event)
            ctx.should_call_send(event, _FUND_MARKDOWN, bot=bot, result=None, exception=None)


async def test_fund_handler_includes_holdings_section(app: App):
    from src.plugins.fund import fund_query

    with patch(
        "src.plugins.fund.query_by_code_type",
        new=AsyncMock(return_value=("基金A\n代码: 1", "十大重仓股\n1. X 1.00%")),
    ):
        async with app.test_matcher(fund_query) as ctx:
            bot = _bot(ctx)
            event = qh.make_group_event("000001")

            ctx.receive_event(bot, event)
            expected = MessageSegment.markdown(
                "**基金A**\n\n代码: 1\n\n**十大重仓股**\n\n1. X 1.00%"
            )
            ctx.should_call_send(event, expected, bot=bot, result=None, exception=None)


async def test_fund_handler_private_message(app: App):
    """私聊同样走 Markdown 回复。"""
    from src.plugins.fund import fund_query

    with patch(
        "src.plugins.fund.query_by_code_type",
        new=AsyncMock(return_value=("基金A\n代码: 1", None)),
    ):
        async with app.test_matcher(fund_query) as ctx:
            bot = _bot(ctx)
            # 用 ETF 代码：场外基金会挂重仓股按钮，这里只验证私聊走 Markdown
            event = qh.make_private_event("510300")

            ctx.receive_event(bot, event)
            ctx.should_call_send(
                event,
                MessageSegment.markdown("**基金A**\n\n代码: 1"),
                bot=bot,
                result=None,
                exception=None,
            )


async def test_fund_handler_unknown_code_is_silent(app: App):
    """未知代码静默失败，不发送任何消息。"""
    from src.plugins.fund import CodeType, fund_query

    with patch("src.plugins.fund.identify_code_type", return_value=CodeType.UNKNOWN):
        async with app.test_matcher(fund_query) as ctx:
            ctx.receive_event(_bot(ctx), qh.make_group_event("000000"))
            ctx.should_pass_rule()


async def test_fund_handler_no_data_is_silent(app: App):
    """查不到数据时静默失败。"""
    from src.plugins.fund import fund_query

    with patch("src.plugins.fund.query_by_code_type", new=AsyncMock(return_value=(None, None))):
        async with app.test_matcher(fund_query) as ctx:
            ctx.receive_event(_bot(ctx), qh.make_group_event("000000"))
            ctx.should_pass_rule()
