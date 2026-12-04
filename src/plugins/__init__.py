"""全局钩子函数 - 消息发送失败处理

QQ 官方机器人没有「查询自己是否被禁言」的接口，所以这里只保留后处理钩子：
Matcher 执行过程中的发送失败统一记录，不向上抛，避免影响其他 Matcher。
"""

from nonebot import logger
from nonebot.adapters import Bot, Event
from nonebot.adapters.qq.exception import ActionFailed, RateLimitException
from nonebot.matcher import Matcher
from nonebot.message import run_postprocessor

# 官方错误码 → 可读原因。平台返回 HTTP 200 + 业务错误码，适配器把非 2xx 也归入 ActionFailed。
# 未收录的码只记原始信息。
_QQ_ERROR_HINTS: dict[int, str] = {
    40034006: "消息内容违规",
    40034105: "主动消息发送失败，用户或群主关闭了主动推送",
    40034128: "被动回复超时或超出次数上限（60 分钟内，群聊 5 次 / 单聊 4 次）",
    40054005: "消息被去重（相同 msg_id + msg_seq 重复发送）",
    40054007: "消息长度超限",
    40054010: "不允许发送 URL",
    40054013: "用户拒收消息",
    11253: "接口仅白名单机器人可用",
}


def _describe_action_failed(exception: ActionFailed) -> str:
    """把 ActionFailed 翻译成一行可读描述。"""
    code = exception.code
    message = exception.message
    trace_id = exception.trace_id
    hint = _QQ_ERROR_HINTS.get(code) if code is not None else None

    parts = [f"code={code}"]
    if message:
        parts.append(f"message={message}")
    if hint:
        parts.append(f"可能原因: {hint}")
    if trace_id:
        parts.append(f"trace_id={trace_id}")
    return ", ".join(parts)


@run_postprocessor
async def handle_send_message_error(
    bot: Bot,
    event: Event,
    matcher: Matcher,
    exception: Exception | None,
) -> None:
    """后处理钩子：记录消息发送失败

    捕获 Matcher 执行过程中抛出的 QQ 适配器 ActionFailed（含限频）。
    只记日志不重新抛出：发送失败时再发错误提示多半也会失败。

    Args:
        bot: Bot 实例
        event: 触发事件
        matcher: 当前 Matcher
        exception: 捕获的异常（如果有）
    """
    if not isinstance(exception, ActionFailed):
        return

    if isinstance(exception, RateLimitException):
        logger.warning(f"触发 QQ 接口限频 ({matcher}): {_describe_action_failed(exception)}")
        return

    logger.warning(f"消息发送失败 ({matcher}) {_describe_action_failed(exception)}")
    logger.debug(f"错误详情: {exception!r}")
