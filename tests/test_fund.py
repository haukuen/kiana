import pytest


@pytest.mark.asyncio
async def test_fund_query_002170_output_consistency(fund_plugin):
    """测试代码 002170 的输出一致性"""
    assert fund_plugin is not None, "fund 插件应该正确加载"
    assert fund_plugin.name == "fund", "插件名称应该是 fund"

    from src.plugins.fund import CodeType, fund_query, identify_code_type

    assert fund_query is not None, "fund_query 匹配器应该存在"
    assert callable(identify_code_type), "identify_code_type 应该是可调用的函数"

    code_type = identify_code_type("002170")
    assert code_type == CodeType.OFF_MARKET_FUND, (
        f"002170 应该被识别为场外基金，实际识别为: {code_type}"
    )

    if hasattr(fund_plugin, "metadata") and fund_plugin.metadata:
        assert "基金查询插件" in fund_plugin.metadata.description

    assert hasattr(fund_query, "type"), "匹配器应该有type属性"
    assert fund_query.type == "message", "匹配器类型应该是message"

    test_codes = ["002170", "510300", "000001.SH"]
    expected_types = [CodeType.OFF_MARKET_FUND, CodeType.ETF, CodeType.INDEX]

    for code, expected_type in zip(test_codes, expected_types, strict=False):
        actual_type = identify_code_type(code)
        assert actual_type == expected_type, (
            f"代码 {code} 应该被识别为 {expected_type.value}，实际识别为: {actual_type.value}"
        )


@pytest.mark.asyncio
async def test_fund_query_002170_with_mocked_data():
    """测试代码 002170 的格式化输出一致性"""
    from src.plugins.fund import CodeType, identify_code_type
    from src.plugins.fund.formatters import format_fund_info

    code_type = identify_code_type("002170")
    assert code_type == CodeType.OFF_MARKET_FUND, (
        f"002170 应该被识别为场外基金，实际识别为: {code_type}"
    )

    import pandas as pd

    basic_info_df = pd.DataFrame(
        {
            "item": ["基金名称", "基金代码", "基金类型"],
            "value": ["东吴移动互联混合C", "002170", "混合型"],
        }
    )

    # 业绩数据
    achievement_df = pd.DataFrame(
        {"周期": ["近1月", "近3月", "近6月", "近1年"], "本产品区间收益": [5.2, -2.1, 8.7, 15.3]}
    )

    # 净值数据
    nav_df = pd.DataFrame(
        {"净值日期": ["2024-01-01", "2024-01-02", "2024-01-03"], "日增长率": [0.5, -0.3, 1.2]}
    )

    mock_fund_data = {
        "basic_info": basic_info_df,
        "achievement": achievement_df,
        "nav": nav_df,
        "success": True,
    }

    formatted_output = format_fund_info("002170", mock_fund_data)
    assert formatted_output is not None

    expected_baseline_output = """东吴移动互联混合C
代码: 002170

最近交易日收益:
2024-01-03: +1.20%
2024-01-02: -0.30%
2024-01-01: +0.50%

阶段收益:
近1月: 5.20%
近3月: -2.10%
近6月: 8.70%
近1年: 15.30%"""

    assert formatted_output == expected_baseline_output, (
        f"输出与基准不一致:\n实际输出:\n{formatted_output}\n期望基准:\n{expected_baseline_output}"
    )

    assert "东吴移动互联混合C" in formatted_output, "输出应该包含基金名称"
    assert "002170" in formatted_output, "输出应该包含基金代码"
    assert "最近交易日收益:" in formatted_output, "输出应该包含收益标题"
    assert "阶段收益:" in formatted_output, "输出应该包含阶段收益标题"

    lines = formatted_output.split("\n")
    assert lines[0] == "东吴移动互联混合C", f"第一行应该是基金名称，实际是: {lines[0]}"
    assert lines[1] == "代码: 002170", f"第二行应该是基金代码，实际是: {lines[1]}"


@pytest.mark.asyncio
async def test_fund_code_identification_consistency():
    """基金代码类型识别测试"""
    from src.plugins.fund import CodeType, identify_code_type

    test_cases = [
        ("002170", CodeType.OFF_MARKET_FUND),  # 东吴移动互联混合C
        ("018957", CodeType.OFF_MARKET_FUND),  # 中航机遇领航混合发起C
        ("510300", CodeType.ETF),  # 沪深300ETF
        ("159915", CodeType.ETF),  # 创业板ETF
        ("163406", CodeType.LOF),  # 兴全合润混合LOF
        ("000001.SZ", CodeType.STOCK),  # 平安银行
        ("600000.SH", CodeType.STOCK),  # 浦发银行
        ("920029.BJ", CodeType.STOCK),  # 开发科技
        ("000001.SH", CodeType.INDEX),  # 上证指数
        ("399001.SZ", CodeType.INDEX),  # 深证成指
        # 000 开头的纯 6 位与上证指数重叠，按场外基金处理
        ("000001", CodeType.OFF_MARKET_FUND),  # 华夏成长混合
        ("000216", CodeType.OFF_MARKET_FUND),  # 华安黄金ETF联接A
        ("399001", CodeType.INDEX),  # 深证指数不重叠，不带后缀也认
    ]

    for code, expected_type in test_cases:
        code_type = identify_code_type(code)
        assert code_type == expected_type, (
            f"代码 {code} 应该被识别为 {expected_type.value}，实际识别为: {code_type.value}"
        )


@pytest.mark.asyncio
async def test_fund_format_structure_consistency():
    import pandas as pd

    from src.plugins.fund.formatters import format_fund_info

    basic_info_df = pd.DataFrame(
        {"item": ["基金名称", "基金代码"], "value": ["测试基金", "TEST001"]}
    )

    achievement_df = pd.DataFrame({"周期": ["近1月", "近3月"], "本产品区间收益": [1.0, 2.0]})

    nav_df = pd.DataFrame({"净值日期": ["2024-01-01", "2024-01-02"], "日增长率": [0.1, 0.2]})

    mock_fund_data = {
        "basic_info": basic_info_df,
        "achievement": achievement_df,
        "nav": nav_df,
        "success": True,
    }

    formatted_output = format_fund_info("TEST001", mock_fund_data)
    assert formatted_output is not None

    lines = formatted_output.split("\n")

    # 验证基本结构
    assert len(lines) >= 8, "输出应该至少有8行"
    assert lines[0] == "测试基金", "第一行应该是基金名称"
    assert lines[1] == "代码: TEST001", "第二行应该是基金代码"
    assert lines[2] == "", "第三行应该是空行"
    assert lines[3] == "最近交易日收益:", "第四行应该是收益标题"

    assert "最近交易日收益:" in formatted_output, "应该包含最近交易日收益部分"
    assert "阶段收益:" in formatted_output, "应该包含阶段收益部分"
    assert "2024-01-01" in formatted_output, "应该包含第一个净值日期"
    assert "2024-01-02" in formatted_output, "应该包含第二个净值日期"
    assert "近1月" in formatted_output, "应该包含近1月数据"
    assert "近3月" in formatted_output, "应该包含近3月数据"


@pytest.mark.asyncio
async def test_fund_code_type_edge_cases():
    """基金代码边界情况测试"""
    from src.plugins.fund import CodeType, identify_code_type

    edge_cases = [
        ("", CodeType.UNKNOWN),
        ("ABC", CodeType.UNKNOWN),
        ("12345", CodeType.UNKNOWN),  # 5位数字
        ("1234567", CodeType.UNKNOWN),  # 7位数字
        ("123456789", CodeType.UNKNOWN),  # 9位数字
        # 有效代码格式
        ("002170", CodeType.OFF_MARKET_FUND),  # 6位数字 - 场外基金
        ("000001.SZ", CodeType.STOCK),  # 带交易所后缀
        ("600000.SH", CodeType.STOCK),  # 带交易所后缀
        ("920029.BJ", CodeType.STOCK),  # 北交所股票
        ("000001.SH", CodeType.INDEX),  # 指数
        ("399001.SZ", CodeType.INDEX),  # 指数
    ]

    for code, expected_type in edge_cases:
        code_type = identify_code_type(code)
        assert code_type == expected_type, (
            f"代码 '{code}' 应该被识别为 {expected_type.value}，实际识别为: {code_type.value}"
        )


async def test_fund_formatters_return_none_on_bad_data():
    """格式化出错时返回 None，不把异常原文当成回复内容发给用户。"""
    from src.plugins.fund.formatters import format_fund_holdings, format_fund_info

    bad = {"success": True}  # 缺必需字段，触发 KeyError
    assert format_fund_info("002170", bad) is None
    assert format_fund_holdings("002170", bad) is None


# ---------- 腾讯行情 ----------


def _tencent_payload(symbol: str, kline_key: str = "qfqday") -> dict:
    """构造腾讯 newfqkline 返回（取自 2026-12-11 盛新锂能真实数据）"""
    qt = [""] * 50
    qt[1], qt[2], qt[3], qt[4], qt[5], qt[6] = (
        "盛新锂能",
        "002240",
        "17.81",
        "17.90",
        "17.49",
        "442759",
    )
    qt[31], qt[32], qt[33], qt[34], qt[37] = "-0.09", "-0.50", "17.81", "17.10", "77330"
    rows = [
        ["2026-12-09", "17.40", "17.37", "17.55", "17.19", "152963.00"],
        ["2026-12-10", "17.45", "17.90", "18.05", "17.31", "214207.00", {}, "2.35"],
        ["2026-12-11", "17.49", "17.81", "17.81", "17.10", "442759.00"],
    ]
    return {"code": 0, "data": {symbol: {kline_key: rows, "qt": {symbol: qt}}}}


@pytest.mark.parametrize(
    ("code", "symbol"),
    [
        ("002240.SZ", "sz002240"),
        ("002240.sz", "sz002240"),
        ("600000.SH", "sh600000"),
        ("920029.BJ", "bj920029"),
        ("000001.SH", "sh000001"),
        ("510300", "sh510300"),
        ("588000", "sh588000"),
        ("501018", "sh501018"),
        ("159915", "sz159915"),
        ("163406", "sz163406"),
        ("399006", "sz399006"),
    ],
)
def test_to_tencent_symbol(code: str, symbol: str):
    from src.plugins.fund.data_fetcher import to_tencent_symbol

    assert to_tencent_symbol(code) == symbol


@pytest.mark.parametrize("kline_key", ["qfqday", "day"])
def test_parse_tencent_kline(kline_key: str):
    """个股/ETF 返回 qfqday，指数/LOF 返回 day，两种都要认。"""
    from src.plugins.fund.data_fetcher import _parse_tencent_kline

    quote = _parse_tencent_kline("sz002240", _tencent_payload("sz002240", kline_key))

    assert quote is not None
    assert (quote.name, quote.price, quote.change, quote.change_pct) == (
        "盛新锂能",
        17.81,
        -0.09,
        -0.50,
    )
    assert quote.amount == 773_300_000  # 万元 → 元
    assert list(quote.history["日期"]) == ["2026-12-09", "2026-12-10", "2026-12-11"]
    assert round(quote.history["涨跌幅"].iloc[-1], 2) == -0.50


def test_parse_tencent_kline_star_market_volume_in_hands():
    """科创板的成交量腾讯给的是「股」，要换算成手，和其余板块一致。"""
    from src.plugins.fund.data_fetcher import _parse_tencent_kline

    payload = _tencent_payload("sh688981")
    data = payload["data"]["sh688981"]
    data["qt"]["sh688981"][6] = "64200428"
    data["qfqday"][-1][5] = "64200428.00"

    quote = _parse_tencent_kline("sh688981", payload)

    assert quote is not None
    assert quote.volume == 642004.28
    assert quote.history["成交量"].iloc[-1] == 642004.28


def test_parse_tencent_kline_unknown_code():
    """代码不存在时腾讯返回空 qt 和空日线。"""
    from src.plugins.fund.data_fetcher import _parse_tencent_kline

    payload = {"code": 0, "data": {"sz000000": {"day": [], "qt": {"sz000000": []}}}}
    assert _parse_tencent_kline("sz000000", payload) is None
    assert _parse_tencent_kline("sz000000", {"code": 0, "data": {}}) is None


async def test_get_market_quote_ignores_env_proxy():
    """国内接口直连：不读 HTTPS_PROXY，请求带上前复权参数。"""
    from unittest.mock import AsyncMock, MagicMock, patch

    from src.plugins.fund.data_fetcher import TENCENT_KLINE_URL, get_market_quote

    response = MagicMock()
    response.json.return_value = _tencent_payload("sz002240")
    client = AsyncMock()
    client.get.return_value = response
    client.__aenter__.return_value = client
    with patch(
        "src.plugins.fund.data_fetcher.httpx.AsyncClient", return_value=client
    ) as client_cls:
        quote = await get_market_quote("002240.SZ", 10)

    assert quote is not None
    assert client_cls.call_args.kwargs["trust_env"] is False
    assert client.get.call_args.args[0] == TENCENT_KLINE_URL
    assert client.get.call_args.kwargs["params"] == {"param": "sz002240,day,,,10,qfq"}


async def test_get_market_quote_returns_none_on_http_error():
    from unittest.mock import AsyncMock, patch

    import httpx

    from src.plugins.fund.data_fetcher import get_market_quote

    client = AsyncMock()
    client.get.side_effect = httpx.ConnectError("boom")
    client.__aenter__.return_value = client
    with patch("src.plugins.fund.data_fetcher.httpx.AsyncClient", return_value=client):
        assert await get_market_quote("002240.SZ", 10) is None


def test_akshare_domains_bypass_proxy():
    """akshare 用 requests，场外基金的国内域名要在 NO_PROXY 里，否则会绕到境外代理。"""
    import requests.utils

    import src.plugins.fund.data_fetcher  # noqa: F401  导入时写入 NO_PROXY

    for url in (
        "https://fund.eastmoney.com/pingzhongdata/002170.js",
        "https://api.fund.eastmoney.com/f10/lsjz",
        "https://danjuanfunds.com/djapi/fund/002170",
    ):
        assert requests.utils.should_bypass_proxies(url, None), url


@pytest.mark.parametrize(
    ("akshare_func", "query", "expected_kwargs"),
    [
        (
            "fund_individual_basic_info_xq",
            "get_fund_data",
            # 雪球的接口支持 timeout，要传进去，线程才会按时返回
            {"symbol": "002170", "timeout": 0.2},
        ),
        ("fund_portfolio_hold_em", "get_fund_holdings", None),
    ],
)
async def test_hung_akshare_call_times_out_off_the_default_executor(
    monkeypatch: pytest.MonkeyPatch, akshare_func: str, query: str, expected_kwargs: dict | None
):
    """akshare 的请求挂住时限时返回失败，而且跑在专用线程池里。

    东方财富的接口在 akshare 里不带超时；要是跑在 asyncio.to_thread 的默认线程池里，
    挂住几个就会把全进程共用的线程占光。
    """
    import asyncio
    import threading

    from src.plugins.fund import data_fetcher

    release = threading.Event()
    seen: dict = {}

    def hang(**kwargs):
        seen["thread"] = threading.current_thread().name
        seen["kwargs"] = kwargs
        release.wait(timeout=10)

    monkeypatch.setattr(data_fetcher, "AKSHARE_TIMEOUT", 0.2)
    monkeypatch.setattr(data_fetcher.ak, akshare_func, hang)
    try:
        result = await asyncio.wait_for(getattr(data_fetcher, query)("002170"), timeout=5)
    finally:
        release.set()

    assert result == {"success": False, "error": "请求超时"}
    assert seen["thread"].startswith("kiana-akshare")
    if expected_kwargs is not None:
        assert seen["kwargs"] == expected_kwargs


@pytest.mark.parametrize(
    ("code", "code_type", "expected_price", "expected_change"),
    [
        ("002240.SZ", "STOCK", "最新价: 17.81", "涨跌幅: -0.50% (-0.09)"),
        ("510300", "ETF", "最新价: 17.810", "涨跌幅: -0.50% (-0.090)"),
        ("000001.SH", "INDEX", "最新点位: 17.81", "涨跌幅: -0.50% (-0.09)"),
    ],
)
def test_format_market_quote(code, code_type, expected_price, expected_change):
    from src.plugins.fund import CodeType
    from src.plugins.fund.data_fetcher import _parse_tencent_kline
    from src.plugins.fund.formatters import format_market_quote

    quote = _parse_tencent_kline("sz002240", _tencent_payload("sz002240"))
    assert quote is not None

    lines = format_market_quote(code, CodeType[code_type], quote).splitlines()

    assert lines[:3] == ["盛新锂能", f"代码: {code}", ""]
    assert lines[3] == expected_price
    assert lines[4] == expected_change
    assert lines[6:8] == ["成交量: 44.28万手", "成交额: 7.73亿"]
    # 第一行没有前收盘、算不出涨跌幅，不显示
    assert lines[-2].startswith("2026-12-11: -0.50%")
    assert lines[-1].startswith("2026-12-10: +3.05%")


if __name__ == "__main__":
    pytest.main([__file__, "-v", "-s"])
