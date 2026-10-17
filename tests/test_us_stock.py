from datetime import datetime

import pytest
from nonebot.adapters.onebot.v11 import Bot, GroupMessageEvent, Message
from nonebot.adapters.onebot.v11.event import Sender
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
    from src.plugins.us_stock import qqq

    async with app.test_api() as ctx:
        bot = ctx.create_bot(base=Bot, self_id="987654321")
        event = create_group_event("qqq")

        result = await qqq.rule(bot, event, {})
        assert result is True, "qqq 消息应该匹配 qqq matcher 规则"


@pytest.mark.asyncio
async def test_qqq_matcher_rule_not_matches(app: App):
    """测试 qqq matcher 的规则不匹配其他消息"""
    from src.plugins.us_stock import qqq

    async with app.test_matcher(qqq) as ctx:
        bot = ctx.create_bot(base=Bot, self_id="987654321")
        event = create_group_event("hello")

        ctx.receive_event(bot, event)
        ctx.should_not_pass_rule()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "message",
    [
        "$AAPL",
        "$aapl",
        "$QQQ",
        "$BRK.B",
        "$AAPL $TSLA $NVDA",
        "$SPX",
        "$F",
    ],
)
async def test_us_stock_matcher_matches(app: App, message: str):
    """$TICKER 及批量形式应该匹配美股 matcher 规则"""
    from src.plugins.us_stock import us_stock

    async with app.test_api() as ctx:
        bot = ctx.create_bot(base=Bot, self_id="987654321")
        event = create_group_event(message)

        result = await us_stock.rule(bot, event, {})
        assert result is True, f"{message} 应该匹配美股 matcher 规则"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "message",
    [
        "$100",
        "dinner $50",
        "AAPL",
        "$AAPL 回调了怎么办",
        "看看 $TSLA 吧",
        "$TOOLONGTICKER",
        "$",
        "$AAPL$TSLA",
    ],
)
async def test_us_stock_matcher_not_matches(app: App, message: str):
    """数字、夹在句子中、超长代码等不应触发"""
    from src.plugins.us_stock import us_stock

    async with app.test_matcher(us_stock) as ctx:
        bot = ctx.create_bot(base=Bot, self_id="987654321")
        event = create_group_event(message)

        ctx.receive_event(bot, event)
        ctx.should_not_pass_rule()


def test_normalize_ticker():
    """测试 ticker 归一化：大小写、点分后缀、指数别名"""
    from src.plugins.us_stock import normalize_ticker

    assert normalize_ticker("aapl") == "AAPL"
    assert normalize_ticker("brk.b") == "BRK-B"
    assert normalize_ticker("SPX") == "^GSPC"
    assert normalize_ticker("VIX") == "^VIX"
    assert normalize_ticker("QQQ") == "QQQ"


def test_extract_tickers_preserves_order_and_dedupes():
    """测试从消息中提取 ticker：保序、去重"""
    from src.plugins.us_stock import extract_tickers

    assert extract_tickers("$AAPL $TSLA $aapl") == ["AAPL", "TSLA"]
    assert extract_tickers("$SPX $DJI") == ["^GSPC", "^DJI"]
    assert extract_tickers("no ticker here") == []


def test_format_message_is_compact():
    """测试输出格式为简洁的 代码 价格（涨幅）"""
    from src.plugins.us_stock import StockQuote

    quote = StockQuote(
        symbol="QQQ",
        name="纳斯达克100ETF",
        price=732.07,
        change=8.37,
        percent=1.16,
        currency="USD",
    )
    assert quote.format_message() == "QQQ 732.07（+1.16%）"

    down = StockQuote(
        symbol="AAPL",
        name="苹果",
        price=150.0,
        change=-2.0,
        percent=-1.32,
        currency="USD",
    )
    assert down.format_message() == "AAPL 150.00（-1.32%）"


def test_query_result_formats_failed_symbols():
    """测试批量结果中失效代码的展示"""
    from src.plugins.us_stock import QueryResult, StockQuote

    result = QueryResult(
        quotes=[
            StockQuote("AAPL", "苹果", 333.63, 1.2, 0.36, "USD"),
        ],
        failed_symbols=["FAKE1"],
    )
    text = result.format_message()
    assert "AAPL 333.63（+0.36%）" in text
    assert "未找到: FAKE1" in text


@pytest.mark.asyncio
async def test_fetch_quotes_marks_invalid_symbol_failed():
    """测试失效代码会被归入 failed_symbols 而不影响有效代码"""
    from src.plugins.us_stock import fetch_quotes

    result = await fetch_quotes(["QQQ", "ZZZZZZ"])
    assert any(q.symbol == "QQQ" for q in result.quotes), "QQQ 行情获取失败"
    assert "ZZZZZZ" in result.failed_symbols, "无效代码应归入 failed_symbols"


@pytest.mark.asyncio
async def test_fetch_quotes_live_qqq():
    """真实接口冒烟：QQQ 行情应为正数（CI 环境网络异常时允许跳过）"""
    from src.plugins.us_stock import fetch_quotes

    result = await fetch_quotes(["QQQ"])
    if not result.quotes:
        pytest.skip("网络不可用，跳过真实接口冒烟")
    assert result.quotes[0].price > 0
