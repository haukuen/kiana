"""美股行情插件的测试（QQ 官方适配器）。"""

import re
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from nonebot.adapters.qq import Bot as QQBot
from nonebug import App

from tests import qq_event_helpers as qh


def _bot(ctx):
    return ctx.create_bot(base=QQBot, self_id=qh.BOT_APP_ID, bot_info=qh.bot_info())


# ---------- qqq 快捷查询的触发规则 ----------


@pytest.mark.asyncio
async def test_qqq_rule_matches_qq_group_message(app: App):
    """测试 QQ 官方群消息：不 @机器人 直接发 qqq 能匹配"""
    from src.plugins.qqq import qqq

    async with app.test_api() as ctx:
        result = await qqq.rule(_bot(ctx), qh.make_group_event("qqq"), {})

        assert result is True, "QQ 群消息 qqq 应该匹配规则"


@pytest.mark.asyncio
async def test_qqq_rule_matches_qq_group_message_with_bot_mention(app: App):
    """测试 QQ 官方群消息：@机器人 后发 qqq 也能匹配（原生 on_fullmatch 会因前导空格失配）"""
    from src.plugins.qqq import qqq

    async with app.test_api() as ctx:
        event = qh.make_group_event(f"<@{qh.BOT_OPENID}> qqq", mentions=qh.at_bot())

        result = await qqq.rule(_bot(ctx), event, {})

        assert result is True, "@机器人 后发 qqq 应该匹配规则"


@pytest.mark.asyncio
async def test_qqq_rule_rejects_other_qq_group_message(app: App):
    """测试 QQ 官方群消息：其他文本不匹配"""
    from src.plugins.qqq import qqq

    async with app.test_matcher(qqq) as ctx:
        ctx.receive_event(_bot(ctx), qh.make_group_event("hello"))
        ctx.should_not_pass_rule()


# ---------- $代码 的触发规则与代码规范化 ----------


@pytest.mark.parametrize(
    ("text", "ticker"),
    [
        ("$AAPL", "AAPL"),
        ("$aapl", "aapl"),
        ("＄nvda", "nvda"),  # 中文输入法的全角美元符
        ("$ BRK.B", "BRK.B"),
        ("$BRK-B", "BRK-B"),
        ("$BRK/B", "BRK/B"),
        ("$NDX", "NDX"),
    ],
)
def test_ticker_pattern_matches(text: str, ticker: str):
    from src.plugins.qqq import _TICKER_PATTERN

    matched = re.search(_TICKER_PATTERN, text)
    assert matched is not None
    assert matched.group(1) == ticker


@pytest.mark.parametrize(
    "text",
    [
        "$100",  # 金额
        "$",
        "AAPL",  # 不带 $ 不触发，避免 AI / OK / GO 这类真实代码误触发聊天
        "$AAPL 怎么样",  # 只认整条消息
        "今天 $AAPL",
        "$TOOLONGTICKER",
    ],
)
def test_ticker_pattern_rejects(text: str):
    from src.plugins.qqq import _TICKER_PATTERN

    assert re.search(_TICKER_PATTERN, text) is None


@pytest.mark.parametrize(
    ("raw", "ticker"),
    [
        ("aapl", "AAPL"),  # 腾讯只认大写
        (" nvda ", "NVDA"),
        ("brk.b", "BRK.B"),
        ("BRK-B", "BRK.B"),  # 股票类别统一成点
        ("BRK/B", "BRK.B"),
        ("spx", "INX"),  # 腾讯不认 SPX
        ("NDX", "NDX"),
    ],
)
def test_normalize_ticker(raw: str, ticker: str):
    from src.plugins.qqq import normalize_ticker

    assert normalize_ticker(raw) == ticker


@pytest.mark.asyncio
async def test_us_stock_rule_matches_with_bot_mention(app: App):
    """@机器人 后发 $AAPL 也能匹配。"""
    from src.plugins.qqq import us_stock

    async with app.test_api() as ctx:
        event = qh.make_group_event(f"<@{qh.BOT_OPENID}> $AAPL", mentions=qh.at_bot())

        assert await us_stock.rule(_bot(ctx), event, {}) is True


# ---------- 腾讯分时接口解析 ----------


def _minute_payload(
    pandata: object = "",
    symbol: str = "usQQQ",
    full_code: str = "QQQ.OQ",
    name: str = "纳指100ETF-Invesco",
) -> dict:
    """构造腾讯分时接口返回（qt 字段位置同 qt.gtimg.cn）；返回体按请求的代码回显键"""
    fields = ["delay", name, full_code, "640.57", "632.60", "633.65"]
    fields += ["0"] * 24
    fields += ["2026-12-11 16:00:02", "7.97", "1.26", "645.28", "631.68", "USD"]
    return {
        "code": 0,
        "data": {
            symbol: {
                "data": {"data": ["1600 640.57 54955567"], "date": "20261211"},
                "qt": {symbol: fields, "v_usDJI": ["200", "道琼斯"]},
                "pandata": pandata,
            }
        },
    }


# 2026-12-11 QQQ 盘后实测数据
_AFTER_HOURS = {
    "last": "642.32",
    "pct": "0.27",
    "netchange": "1.75",
    "time": "2026-12-11 20:01:00",
    "tag": "after",
}

# 2026-12-14 QQQ 盘前实测数据（pandata.time 是美东时间）
_PRE_MARKET = {
    "last": "642.28",
    "volume": "622247",
    "pct": "0.27",
    "netchange": "1.71",
    "time": "2026-12-14 04:02:12",
    "tag": "before",
    "season": "EST",
}

# 没有盘外行情时腾讯的返回（指数、带点代码省略后缀时都是这样）
_EMPTY_PANDATA = {"last": -1, "volume": "", "pct": "", "time": "", "tag": "", "season": "EST"}


def test_parse_tencent_minute_regular_session():
    """常规时段：没有盘外行情，名称取腾讯的中文名。"""
    from src.plugins.qqq import _parse_tencent_minute

    parsed = _parse_tencent_minute(_minute_payload(_EMPTY_PANDATA), "usQQQ")

    assert parsed is not None
    quote, full_code, has_pandata = parsed
    assert quote.name == "纳指100ETF-Invesco"
    assert (quote.price, quote.change, quote.percent, quote.prev_close) == (
        640.57,
        7.97,
        1.26,
        632.60,
    )
    assert (full_code, has_pandata) == ("QQQ.OQ", False)
    assert quote.ext_label is None
    assert quote.format_message() == "640.57（+1.26%）"


def test_parse_tencent_minute_after_hours():
    """盘后：常规时段报价停在收盘价，盘后最新价从 pandata 取。"""
    from src.plugins.qqq import _parse_tencent_minute

    parsed = _parse_tencent_minute(_minute_payload(_AFTER_HOURS), "usQQQ")

    assert parsed is not None
    quote, _, has_pandata = parsed
    assert has_pandata is True
    assert (quote.ext_label, quote.ext_price, quote.ext_percent) == ("盘后", 642.32, 0.27)
    assert quote.format_message() == "640.57（+1.26%） 盘后 642.32（+0.27%）"


def test_parse_tencent_minute_pre_market():
    from src.plugins.qqq import _parse_tencent_minute

    parsed = _parse_tencent_minute(_minute_payload(_PRE_MARKET), "usQQQ")

    assert parsed is not None
    quote, _, has_pandata = parsed
    assert has_pandata is True
    assert (quote.ext_label, quote.ext_price, quote.ext_percent) == ("盘前", 642.28, 0.27)
    assert quote.format_message() == "640.57（+1.26%） 盘前 642.28（+0.27%）"


@pytest.mark.parametrize(
    "pandata",
    [
        # 比常规时段报价旧：开盘后 pandata 还留着上一时段的数据，不能显示
        {**_AFTER_HOURS, "time": "2026-12-11 15:59:00"},
        {**_AFTER_HOURS, "tag": "unknown"},
        {**_AFTER_HOURS, "tag": "pre"},
        {**_AFTER_HOURS, "last": "0"},
        {**_AFTER_HOURS, "last": "--"},
        {"tag": "after"},
        _EMPTY_PANDATA,
        [],
        None,
    ],
)
def test_parse_tencent_minute_ignores_stale_or_bad_extended(pandata):
    from src.plugins.qqq import _parse_tencent_minute

    parsed = _parse_tencent_minute(_minute_payload(pandata), "usQQQ")

    assert parsed is not None
    assert parsed[0].ext_label is None


def test_parse_tencent_minute_unknown_symbol():
    """代码不存在时腾讯回空 qt，解析结果为 None（区别于请求失败）。"""
    from src.plugins.qqq import _parse_tencent_minute

    assert _parse_tencent_minute({"code": 0, "data": {}}, "usQQQ") is None
    payload = _minute_payload()
    payload["data"]["usQQQ"]["qt"]["usQQQ"] = []
    assert _parse_tencent_minute(payload, "usQQQ") is None


def test_format_with_name_and_low_price():
    from src.plugins.qqq import UsQuote

    quote = UsQuote(
        name="某低价股",
        price=0.4321,
        change=0.01,
        percent=2.37,
        open=0.42,
        high=0.44,
        low=0.41,
        prev_close=0.4221,
    )
    # 不足 1 美元保留 4 位小数，否则看不出变化
    assert quote.format_with_name("ABCD") == "某低价股 ABCD\n0.4321（+2.37%）"


# ---------- fetch_us_quote ----------


def _mock_client(*payloads: dict | Exception) -> AsyncMock:
    """按调用顺序返回 payloads 的 httpx.AsyncClient 替身；元素是异常时抛出"""
    responses = []
    for payload in payloads:
        if isinstance(payload, Exception):
            responses.append(payload)
            continue
        response = MagicMock()
        response.json.return_value = payload
        responses.append(response)
    client = AsyncMock()
    client.get.side_effect = responses
    client.__aenter__.return_value = client
    return client


@pytest.mark.asyncio
async def test_fetch_us_quote_ignores_env_proxy():
    """国内接口直连，不读 HTTPS_PROXY；有 pandata 时只请求一次。"""
    from src.plugins.qqq import TENCENT_MINUTE_URL, fetch_us_quote

    client = _mock_client(_minute_payload(_AFTER_HOURS, symbol="usAAPL", full_code="AAPL.OQ"))
    with patch("src.plugins.qqq.httpx.AsyncClient", return_value=client) as client_cls:
        quote = await fetch_us_quote("AAPL")

    assert quote is not None
    assert quote.ext_label == "盘后"
    assert client_cls.call_args.kwargs["trust_env"] is False
    assert client.get.call_args.args[0] == TENCENT_MINUTE_URL
    assert client.get.call_args.kwargs["params"] == {"code": "usAAPL"}
    assert client.get.await_count == 1


@pytest.mark.asyncio
async def test_fetch_us_quote_retries_dotted_ticker_with_full_code():
    """BRK.B 省略交易所后缀时腾讯不给 pandata，要用完整代码 BRK.B.N 再请求一次（实测）。"""
    from src.plugins.qqq import fetch_us_quote

    brk = {"name": "伯克希尔B", "full_code": "BRK.B.N"}
    client = _mock_client(
        _minute_payload(_EMPTY_PANDATA, symbol="usBRK.B", **brk),
        _minute_payload(_AFTER_HOURS, symbol="usBRK.B.N", **brk),
    )
    with patch("src.plugins.qqq.httpx.AsyncClient", return_value=client):
        quote = await fetch_us_quote("BRK.B")

    assert quote is not None
    assert quote.ext_label == "盘后"
    assert [c.kwargs["params"]["code"] for c in client.get.call_args_list] == [
        "usBRK.B",
        "usBRK.B.N",
    ]


@pytest.mark.asyncio
async def test_fetch_us_quote_does_not_retry_plain_ticker_without_pandata():
    """常规时段 pandata 本来就是空的，不带点的代码不能因此多请求一次。"""
    from src.plugins.qqq import fetch_us_quote

    client = _mock_client(_minute_payload(_EMPTY_PANDATA, symbol="usAAPL", full_code="AAPL.OQ"))
    with patch("src.plugins.qqq.httpx.AsyncClient", return_value=client):
        quote = await fetch_us_quote("AAPL")

    assert quote is not None
    assert client.get.await_count == 1


@pytest.mark.asyncio
async def test_fetch_us_quote_unknown_ticker_returns_none():
    from src.plugins.qqq import fetch_us_quote

    client = _mock_client({"code": 0, "data": {"usXXXXX": {"qt": {"usXXXXX": []}}}})
    with patch("src.plugins.qqq.httpx.AsyncClient", return_value=client):
        assert await fetch_us_quote("XXXXX") is None


@pytest.mark.asyncio
async def test_fetch_us_quote_raises_on_http_error():
    """请求失败要和「代码不存在」区分开，回复的提示不同。"""
    from src.plugins.qqq import QuoteFetchError, fetch_us_quote

    client = _mock_client(httpx.ConnectError("boom"))
    with (
        patch("src.plugins.qqq.httpx.AsyncClient", return_value=client),
        pytest.raises(QuoteFetchError),
    ):
        await fetch_us_quote("AAPL")


# ---------- handler ----------


def _fake_quote(name: str = "纳指100ETF-Invesco"):
    from src.plugins.qqq import UsQuote

    return UsQuote(
        name=name,
        price=732.07,
        change=8.37,
        percent=1.16,
        open=725.15,
        high=733.96,
        low=724.03,
        prev_close=723.70,
    )


@pytest.fixture
def fake_fetch(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """替换 fetch_us_quote 并清空冷却记录"""
    from src.plugins import qqq as qqq_plugin

    fetch = AsyncMock(return_value=_fake_quote())
    monkeypatch.setattr(qqq_plugin, "fetch_us_quote", fetch)
    qqq_plugin.cooldown_manager._last_call.clear()
    return fetch


@pytest.mark.asyncio
async def test_qqq_handles_qq_group_message(app: App, fake_fetch: AsyncMock):
    """qqq 快捷查询只回一行价格，格式保持不变"""
    from src.plugins.qqq import qqq

    async with app.test_matcher(qqq) as ctx:
        bot = _bot(ctx)
        event = qh.make_group_event("qqq")

        ctx.receive_event(bot, event)
        ctx.should_call_send(event, "732.07（+1.16%）", bot=bot, result=None, exception=None)

    fake_fetch.assert_awaited_once_with("QQQ")


@pytest.mark.asyncio
async def test_us_stock_replies_with_name_and_ticker(app: App, fake_fetch: AsyncMock):
    from src.plugins.qqq import us_stock

    fake_fetch.return_value = _fake_quote("苹果")
    async with app.test_matcher(us_stock) as ctx:
        bot = _bot(ctx)
        event = qh.make_group_event("$aapl")

        ctx.receive_event(bot, event)
        ctx.should_call_send(
            event, "苹果 AAPL\n732.07（+1.16%）", bot=bot, result=None, exception=None
        )

    fake_fetch.assert_awaited_once_with("AAPL")


@pytest.mark.asyncio
async def test_us_stock_unknown_ticker(app: App, fake_fetch: AsyncMock):
    from src.plugins.qqq import us_stock

    fake_fetch.return_value = None
    async with app.test_matcher(us_stock) as ctx:
        bot = _bot(ctx)
        event = qh.make_group_event("$XXXXX")

        ctx.receive_event(bot, event)
        ctx.should_call_send(event, "没有找到美股代码 XXXXX", bot=bot, result=None, exception=None)


@pytest.mark.asyncio
async def test_us_stock_fetch_error(app: App, fake_fetch: AsyncMock):
    from src.plugins.qqq import QuoteFetchError, us_stock

    fake_fetch.side_effect = QuoteFetchError("boom")
    async with app.test_matcher(us_stock) as ctx:
        bot = _bot(ctx)
        event = qh.make_group_event("$AAPL")

        ctx.receive_event(bot, event)
        ctx.should_call_send(
            event, "获取美股行情失败，请稍后重试", bot=bot, result=None, exception=None
        )


@pytest.mark.asyncio
async def test_cooldown_is_per_ticker_in_group(
    app: App, fake_fetch: AsyncMock, monkeypatch: pytest.MonkeyPatch
):
    """同一群：同一代码冷却期内拦下，换个代码照常查。"""
    from src.plugins import qqq as qqq_plugin
    from src.plugins.qqq import us_stock

    # 冻结时间：剩余秒数按 int 截断，真实时钟走过一点就会从 10 变成 9
    monkeypatch.setattr(qqq_plugin.time, "time", lambda: 1_000_000.0)
    fake_fetch.return_value = _fake_quote("苹果")
    async with app.test_matcher(us_stock) as ctx:
        bot = _bot(ctx)

        first = qh.make_group_event("$AAPL")
        ctx.receive_event(bot, first)
        ctx.should_call_send(
            first, "苹果 AAPL\n732.07（+1.16%）", bot=bot, result=None, exception=None
        )

        again = qh.make_group_event("$aapl")
        ctx.receive_event(bot, again)
        ctx.should_call_send(
            again, "冷却中，请等待 10 秒后再试", bot=bot, result=None, exception=None
        )

        other = qh.make_group_event("$NVDA")
        ctx.receive_event(bot, other)
        ctx.should_call_send(
            other, "苹果 NVDA\n732.07（+1.16%）", bot=bot, result=None, exception=None
        )


@pytest.mark.asyncio
async def test_ticker_query_switch(app: App, fake_fetch: AsyncMock, monkeypatch):
    """关掉 qqq_enable_ticker_query 后 $代码 不触发，qqq 快捷查询不受影响。"""
    from src.plugins import qqq as qqq_plugin

    monkeypatch.setattr(qqq_plugin.config, "qqq_enable_ticker_query", False)
    async with app.test_matcher(qqq_plugin.us_stock) as ctx:
        ctx.receive_event(_bot(ctx), qh.make_group_event("$AAPL"))
        ctx.should_not_pass_rule()

    async with app.test_api() as ctx:
        assert await qqq_plugin.qqq.rule(_bot(ctx), qh.make_group_event("qqq"), {}) is True


@pytest.mark.asyncio
async def test_fetch_us_quote_live():
    """真实请求腾讯接口（依赖网络）"""
    from src.plugins.qqq import fetch_us_quote

    quote = await fetch_us_quote("QQQ")
    assert quote is not None, "QQQ 行情获取失败"
    assert quote.price > 0, f"价格应该是正数，实际是: {quote.price}"


# ---------- 分群白/黑名单 ----------


@pytest.mark.asyncio
async def test_qqq_whitelist_applies_to_qq_group_message(
    app: App, fake_fetch: AsyncMock, monkeypatch: pytest.MonkeyPatch
):
    """测试 QQ 官方群消息受白名单约束，白名单里填的是 group_openid。"""
    from src.plugins import qqq as qqq_plugin

    allowed = "5A4B3C2D1E0F5A4B3C2D1E0F5A4B3C2D"
    monkeypatch.setattr(qqq_plugin.config, "qqq_group_mode", "whitelist")
    monkeypatch.setattr(qqq_plugin.config, "qqq_group_whitelist", [allowed])

    cases = (
        (qqq_plugin.qqq, "qqq", "732.07（+1.16%）"),
        (qqq_plugin.us_stock, "$AAPL", "纳指100ETF-Invesco AAPL\n732.07（+1.16%）"),
    )
    for matcher, text, reply in cases:
        qqq_plugin.cooldown_manager._last_call.clear()
        async with app.test_matcher(matcher) as ctx:
            bot = _bot(ctx)

            # 不在白名单的群：规则不通过
            ctx.receive_event(bot, qh.make_group_event(text))
            ctx.should_not_pass_rule()

            # 在白名单的群：规则通过并回复行情
            in_whitelist = qh.make_group_event(text, group_openid=allowed)
            ctx.receive_event(bot, in_whitelist)
            ctx.should_call_send(in_whitelist, reply, bot=bot, result=None, exception=None)
