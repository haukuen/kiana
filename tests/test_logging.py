"""日志写法的约束。

NoneBot 的 logger 是 loguru。它不认标准库 logging 的 ``exc_info=True``：多余的关键字参数会被
当成 ``str.format`` 的参数——堆栈不输出，消息里有 ``{...}`` 时日志调用自己还会抛 ``KeyError``。
带堆栈要用 ``logger.opt(exception=True)``。
"""

import ast
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]

_LOG_METHODS = {"trace", "debug", "info", "success", "warning", "error", "critical", "exception"}


def _source_files() -> list[Path]:
    return [PROJECT_ROOT / "bot.py", *sorted((PROJECT_ROOT / "src").rglob("*.py"))]


def _logger_calls(tree: ast.AST) -> list[ast.Call]:
    """所有 ``logger.<级别>(...)`` 与 ``logger.opt(...).<级别>(...)`` 调用。"""
    calls = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        if node.func.attr not in _LOG_METHODS:
            continue
        target = node.func.value
        if isinstance(target, ast.Call) and isinstance(target.func, ast.Attribute):
            target = target.func.value  # logger.opt(...).error(...) → logger
        if isinstance(target, ast.Name) and target.id == "logger":
            calls.append(node)
    return calls


def test_logger_calls_do_not_pass_format_kwargs() -> None:
    """日志调用不带关键字参数：loguru 会拿它们去 format 消息，``exc_info=True`` 就是这么失效的。"""
    offenders = []
    checked = 0
    for path in _source_files():
        for call in _logger_calls(ast.parse(path.read_text(encoding="utf-8"))):
            checked += 1
            if call.keywords:
                names = ", ".join(k.arg or "**" for k in call.keywords)
                offenders.append(f"{path.relative_to(PROJECT_ROOT)}:{call.lineno} ({names})")

    assert checked > 50, "没扫到日志调用，检查本身失效了"
    assert not offenders, "这些日志调用带了关键字参数：\n" + "\n".join(offenders)


def test_log_sinks_disable_diagnose() -> None:
    """diagnose 会把堆栈里局部变量的值（cookie、token）写进日志，每个输出都要显式关掉。"""
    tree = ast.parse((PROJECT_ROOT / "bot.py").read_text(encoding="utf-8"))
    sinks = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "add"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "logger"
    ]

    assert sinks, "没找到 logger.add，检查本身失效了"
    for sink in sinks:
        diagnose = next((k.value for k in sink.keywords if k.arg == "diagnose"), None)
        assert isinstance(diagnose, ast.Constant), f"bot.py:{sink.lineno} 没有显式设置 diagnose"
        assert diagnose.value is False, f"bot.py:{sink.lineno}"


async def test_error_log_keeps_traceback_and_survives_braces_in_message() -> None:
    """接口报错信息里带 JSON 花括号时，记日志不能自己抛异常，堆栈要真的记下来。"""
    from nonebot.log import logger as nb_logger

    from src.plugins.fund.data_fetcher import get_fund_data

    # loguru 的日志不经过标准 logging，caplog 抓不到，这里直接挂一个 sink
    records = []
    sink_id = nb_logger.add(lambda message: records.append(message.record), level="ERROR")
    try:
        with patch(
            "src.plugins.fund.data_fetcher.ak.fund_individual_basic_info_xq",
            side_effect=ValueError('接口返回 {"error_code": 400016}'),
        ):
            result = await get_fund_data("002170")
    finally:
        nb_logger.remove(sink_id)

    assert result["success"] is False

    records = [r for r in records if "获取场外基金数据失败" in r["message"]]
    assert len(records) == 1
    assert '{"error_code": 400016}' in records[0]["message"]
    exception = records[0]["exception"]
    assert exception is not None, "堆栈没有记下来"
    assert exception.type is ValueError
    assert exception.traceback is not None
