import html
import re
from io import BytesIO
from typing import Any
from urllib.parse import parse_qs, urlparse

from httpx import AsyncClient
from nonebot import get_plugin_config, logger, on_message
from nonebot.adapters.qq import MessageSegment, QQMessageEvent
from nonebot.exception import MatcherException
from nonebot.plugin import PluginMetadata
from nonebot.rule import Rule
from nonebot.typing import T_State
from PIL import Image

from ..group_permission import create_platform_rule
from ..qq_helpers import get_group_id, get_plain_text, get_user_id
from . import bilibili, douyin, heybox, xiaohongshu
from .config import Config
from .douyin import IOS_HEADER
from .exceptions import (
    APIError,
    DoubiliError,
    ParseError,
    VideoDurationExceededError,
    VideoSizeExceededError,
)

__plugin_meta__ = PluginMetadata(
    name="doubili",
    description="视频解析",
    usage="发送B站、抖音、小红书、小黑盒链接即可下载视频或图片",
    config=Config,
)

config: Config = get_plugin_config(Config)

# QQ 官方每条消息只能带一个媒体文件，抖音多图作品暂时只发第一张。
MAX_IMAGES_PER_NOTE = 1

# 小红书、小黑盒的图文走 Markdown 消息；正文只发前这么多字，避免长文刷屏
POST_TEXT_LIMIT = 250

# 适配器对超过 10MB 的本地媒体改走分片上传，这条路必须带文件名，没给就用 "default"；
# 无扩展名时 QQ 把视频显示成名为 default 的文件（issue #43），所以总是显式给 .mp4。
VIDEO_FILE_NAME = "video.mp4"


def get_doubili_failure_message(platform: str, error: DoubiliError) -> str:
    if isinstance(error, VideoSizeExceededError):
        return f"视频大小超过 {error.max_size_mb:.1f}MB，无法发送"
    if isinstance(error, VideoDurationExceededError):
        return f"视频时长超过 {error.max_duration_sec / 60:.1f} 分钟，无法发送"
    if isinstance(error, ParseError):
        return f"{platform}内容解析失败，请稍后重试"
    if isinstance(error, APIError):
        return f"{platform}内容获取失败，请稍后重试"
    return f"{platform}处理失败，请稍后重试"


async def get_redirect_url(url: str, timeout: float = 10.0) -> str:
    """获取重定向后的URL

    Args:
        url: 原始 URL
        timeout: 超时时间（秒）

    Returns:
        重定向后的 URL 字符串
    """
    async with AsyncClient(follow_redirects=True, timeout=timeout) as client:
        response = await client.get(url)
        return str(response.url)


def _size_exceeded(size: int, max_bytes: int) -> VideoSizeExceededError:
    """``size`` 是服务端报的大小；没报时是中断前已收到的字节数，不是完整大小。"""
    return VideoSizeExceededError(size / 1024 / 1024, max_bytes / 1024 / 1024)


async def download_media(
    url: str, headers: dict | None = None, max_bytes: int | None = None
) -> BytesIO:
    """下载媒体文件到内存

    边收边数字节：给了 ``max_bytes`` 时，一超过就断开连接，不会先把整个文件读进内存。

    Args:
        url: 媒体文件 URL
        headers: 可选的请求头
        max_bytes: 大小上限（字节），None 表示不限

    Returns:
        包含媒体数据的 BytesIO 对象

    Raises:
        VideoSizeExceededError: 超过 max_bytes
    """
    buffer = BytesIO()
    async with (
        AsyncClient(follow_redirects=True, timeout=config.DOWNLOAD_TIMEOUT) as client,
        client.stream("GET", url, headers=headers) as response,
    ):
        response.raise_for_status()
        if max_bytes is not None:
            # 服务端报了大小且已经超限，就不用开始收了
            declared = response.headers.get("Content-Length", "")
            if declared.isdigit() and int(declared) > max_bytes:
                raise _size_exceeded(int(declared), max_bytes)

        async for chunk in response.aiter_bytes():
            buffer.write(chunk)
            if max_bytes is not None and buffer.tell() > max_bytes:
                raise _size_exceeded(buffer.tell(), max_bytes)

    buffer.seek(0)
    return buffer


async def download_video(url: str, headers: dict | None = None) -> BytesIO:
    """下载视频，超过 MAX_VIDEO_SIZE 就中断

    抖音、小红书有的作品下载前拿不到大小，只能下载时卡：收到的字节数一超限就停，
    不等下完。超限的不发：QQ 会把超过 30MB 的视频降级成文件发送。

    Raises:
        VideoSizeExceededError: 视频大小超过 MAX_VIDEO_SIZE
    """
    return await download_media(url, headers=headers, max_bytes=config.MAX_VIDEO_SIZE)


# 创建各平台的规则检查函数
_bilibili_group_rule = create_platform_rule(lambda: config, "bilibili")
_douyin_group_rule = create_platform_rule(lambda: config, "douyin")
_xiaohongshu_group_rule = create_platform_rule(lambda: config, "xiaohongshu")
_heybox_group_rule = create_platform_rule(lambda: config, "heybox")


def _log_matcher_event(
    platform: str,
    event: QQMessageEvent,
    content_id: str | None = None,
    id_type: str = "",
    success: bool = True,
    message: str = "",
) -> None:
    """统一 Matcher 事件日志

    Args:
        platform: 平台名称 (Bilibili/Douyin/Xiaohongshu)
        event: 消息事件
        content_id: 内容ID或URL（成功时必填）
        id_type: ID类型 (bvid/avid/等)，为空则不显示
        success: 是否成功提取
        message: 额外信息（失败时的原因等）
    """
    group_id = get_group_id(event) or "私聊"
    base_info = f"{platform} | 用户: {get_user_id(event)} | 群组: {group_id}"

    if success and content_id:
        id_info = f" ({id_type})" if id_type else ""
        logger.info(f"处理{base_info} | ID: {content_id}{id_info}")
    else:
        extra = f" | {message}" if message else ""
        logger.debug(f"跳过{base_info}{extra}")


async def is_bilibili_link(event: QQMessageEvent, state: T_State) -> bool:
    """检查是否为B站链接（仅内容检查）

    检测阶段提取的 URL 会存入 state["card_url"]，避免处理阶段重复解析。
    """
    message = get_plain_text(event)
    if message and any(pattern.search(message) for pattern in bilibili.PATTERNS.values()):
        state["card_url"] = message
        return True
    return False


bilibili_matcher = on_message(
    rule=Rule(_bilibili_group_rule, is_bilibili_link),
    priority=5,
    block=True,  # 匹配成功后阻止后续 matcher 执行,避免重复处理
)


@bilibili_matcher.handle()
async def handle_bilibili_message(event: QQMessageEvent, state: T_State):
    """处理Bilibili消息"""
    # 优先使用检查阶段缓存的 URL，回退到纯文本
    text_to_parse = state.get("card_url") or get_plain_text(event)
    id_type, video_id = await bilibili.extract_video_id(text_to_parse)
    if not video_id:
        _log_matcher_event("Bilibili", event, success=False, message="未提取到视频ID")
        return

    _log_matcher_event("Bilibili", event, video_id, id_type)

    try:
        # 1. 获取视频流信息
        if id_type == "bvid":
            video_data = await bilibili.get_video_stream(bvid=video_id)
        else:  # avid
            video_data = await bilibili.get_video_stream(avid=int(video_id))

        # 2. 下载并发送视频
        video_bytes = await download_video(video_data["url"], headers=video_data["headers"])
        await bilibili_matcher.send(
            MessageSegment.file_video(video_bytes, file_name=VIDEO_FILE_NAME)
        )

    except DoubiliError as e:
        # 记录详细错误到日志
        logger.warning(f"Bilibili视频获取失败: {e}")
        await bilibili_matcher.finish(get_doubili_failure_message("Bilibili", e))
    except MatcherException:
        raise
    except Exception as e:
        # 记录详细错误到日志（包含堆栈）
        logger.opt(exception=True).error(f"处理Bilibili视频失败: {e}")
        # 向用户发送友好提示
        await bilibili_matcher.finish("视频处理失败，请稍后重试")


async def is_douyin_link(event: QQMessageEvent) -> bool:
    """检查是否为抖音链接（仅内容检查）"""
    message = get_plain_text(event)
    return bool(message) and any(pattern.search(message) for pattern in douyin.PATTERNS.values())


async def is_xiaohongshu_link(event: QQMessageEvent, state: T_State) -> bool:
    """检查是否为小红书链接（仅内容检查）

    检测阶段提取的 URL 会存入 state["card_url"]，避免处理阶段重复解析。
    """
    message = get_plain_text(event)
    if message and any(pattern.search(message) for pattern in xiaohongshu.PATTERNS.values()):
        state["card_url"] = message
        return True
    return False


douyin_matcher = on_message(
    rule=Rule(_douyin_group_rule, is_douyin_link),
    priority=5,
    block=True,  # 匹配成功后阻止后续 matcher 执行,避免重复处理
)


async def _fetch_image_as_jpeg(pic_url: str, headers: dict | None = None) -> BytesIO | None:
    """下载一张图片并转成 JPEG 字节流；失败返回 None（只 warning）。

    图床只有 webp 格式（抖音的直链还带签名、改 URL 模板会破坏签名）。
    QQ 官方文档列出的图片格式是 png/jpg，所以不能让腾讯服务端直接拉 URL，
    只能自己带头下载后再转码上传。``headers`` 由调用方按图床要求传入。
    """
    try:
        raw = await download_media(pic_url, headers=headers)
        with Image.open(raw) as opened:
            # JPEG 不支持透明通道等模式；convert 会生成新图，不能覆盖 opened（否则原句柄不会被关闭）
            rgb = opened.convert("RGB") if opened.mode != "RGB" else opened
            out = BytesIO()
            rgb.save(out, format="JPEG", quality=90)
        out.seek(0)
        return out
    except Exception as e:
        logger.opt(exception=True).warning(f"下载或转码图片失败 {pic_url[:80]}: {e}")
        return None


async def _send_douyin_images(pic_urls: list[str]) -> None:
    """发送抖音图文内容。

    QQ 官方每条消息只能带一个媒体，暂时只发第一张。
    图片走「本地下载 → 转 JPEG → 上传字节」（见 :func:`_fetch_image_as_jpeg`）。
    """
    limited = pic_urls[:MAX_IMAGES_PER_NOTE]
    if len(pic_urls) > MAX_IMAGES_PER_NOTE:
        logger.info(f"抖音图文共 {len(pic_urls)} 张，受 QQ 官方限制只发送前 {len(limited)} 张")
    try:
        for url in limited:
            image = await _fetch_image_as_jpeg(url, headers=IOS_HEADER)
            if image is None:
                await douyin_matcher.finish("图片下载失败")
                return
            await douyin_matcher.send(MessageSegment.file_image(image, file_name="image.jpg"))
    except MatcherException:
        raise
    except Exception as e:
        error_str = str(e)
        if "timeout" in error_str.lower() or "NetWorkError" in error_str:
            logger.warning(f"发送图片超时，但可能已发送: {e}")
        else:
            logger.opt(exception=True).error(f"发送图片失败: {e}")
            await douyin_matcher.finish("图片发送失败")


async def _send_douyin_video(video_url: str) -> None:
    """发送抖音视频"""
    video_data = await download_video(video_url, headers=IOS_HEADER)
    try:
        await douyin_matcher.finish(
            MessageSegment.file_video(video_data, file_name=VIDEO_FILE_NAME)
        )
    except MatcherException:
        raise
    except Exception as e:
        error_str = str(e)
        if "timeout" in error_str.lower() or "NetWorkError" in error_str:
            logger.warning(f"发送视频超时，但可能已发送: {e}")
        else:
            logger.opt(exception=True).error(f"发送视频失败: {e}")
            await douyin_matcher.finish("视频发送失败")


@douyin_matcher.handle()
async def handle_douyin_message(event: QQMessageEvent):
    """处理抖音消息"""
    message = get_plain_text(event)
    content_type, video_id = await douyin.extract_video_info(message)

    if not video_id:
        _log_matcher_event("Douyin", event, success=False, message="未提取到视频ID")
        await douyin_matcher.finish("未找到有效的视频链接")

    _log_matcher_event("Douyin", event, video_id, id_type=content_type)

    try:
        result = await douyin.get_video_info(content_type, video_id)

        if result.video_url and result.duration_ms > config.MAX_VIDEO_DURATION * 1000:
            raise VideoDurationExceededError(result.duration_ms // 1000, config.MAX_VIDEO_DURATION)
        # 解析时已尽量挑了不超限的码率档；这里仍超限说明最小一档也太大，下载前就拦掉
        if result.video_url and result.video_size > config.MAX_VIDEO_SIZE:
            raise VideoSizeExceededError(
                result.video_size / 1024 / 1024, config.MAX_VIDEO_SIZE / 1024 / 1024
            )

        # 无标题作品(desc 为空)不发送空标题消息，否则 QQ 端会显示「该消息类型暂不支持查看」
        if title := (result.title or "").strip():
            await douyin_matcher.send(title)

        if result.pic_urls:
            await _send_douyin_images(result.pic_urls)
            return

        if result.video_url:
            await _send_douyin_video(result.video_url)
            return

        await douyin_matcher.finish("未找到可下载的内容")

    except DoubiliError as e:
        logger.warning(f"抖音视频获取失败: {e}")
        await douyin_matcher.finish(get_doubili_failure_message("抖音", e))
    except MatcherException:
        raise
    except Exception as e:
        logger.opt(exception=True).error(f"处理抖音视频失败: {e}")
        await douyin_matcher.finish("视频处理失败，请稍后重试")


# 小红书消息匹配器
xiaohongshu_matcher = on_message(
    rule=Rule(_xiaohongshu_group_rule, is_xiaohongshu_link),
    priority=5,
    block=True,  # 匹配成功后阻止后续 matcher 执行,避免重复处理
)


async def _process_xiaohongshu_url(jump_url: str) -> str:
    """处理小红书URL，包括短链接解析和参数提取（内部函数）"""
    # 处理短链接
    if "xhslink" in jump_url:
        # 基础安全检查
        try:
            parsed = urlparse(jump_url)
            if parsed.scheme not in {"http", "https"}:
                logger.warning(f"小红书短链接协议异常: {parsed.scheme}")
                return ""
            if len(jump_url) > 2048:
                logger.warning(f"小红书短链接过长: {len(jump_url)} 字符")
                return ""
        except Exception as e:
            logger.opt(exception=True).warning(f"小红书短链接解析异常: {jump_url} - {e}")
            return ""

        # 使用工具函数解析短链接
        try:
            jump_url = await get_redirect_url(jump_url, timeout=10.0)
        except Exception as e:
            logger.opt(exception=True).warning(f"小红书短链接重定向失败: {jump_url} - {e}")
            return ""

    # 提取笔记ID
    pattern = r"(?:/explore/|/discovery/item/|source=note&noteId=)(\w+)"
    if not (matched := re.search(pattern, jump_url)):
        # 如果无法提取ID，回退到原来的方法
        return await xiaohongshu.extract_url(jump_url)

    xhs_id = matched[1]
    # 解析URL参数
    parsed_url = urlparse(jump_url)
    # 解码HTML实体
    decoded_query = html.unescape(parsed_url.query)
    params = parse_qs(decoded_query)

    # 提取xsec_source和xsec_token
    xsec_source = params.get("xsec_source", [None])[0] or "pc_feed"
    xsec_token = params.get("xsec_token", [None])[0]

    # 构造完整URL
    if xsec_token:
        return f"https://www.xiaohongshu.com/explore/{xhs_id}?xsec_source={xsec_source}&xsec_token={xsec_token}"
    return f"https://www.xiaohongshu.com/explore/{xhs_id}?xsec_source={xsec_source}"


async def _extract_xiaohongshu_url(event: QQMessageEvent, state: T_State) -> str:
    """提取小红书目标 URL，优先使用检测阶段缓存。"""
    if (card_url := state.get("card_url")) and (
        resolved_url := await _process_xiaohongshu_url(card_url)
    ):
        return resolved_url

    message = get_plain_text(event)
    return await xiaohongshu.extract_url(message)


def _markdown_safe(text: str) -> str:
    """把外部文本里会被 QQ Markdown 当语法的字符换成全角。

    QQ 的 Markdown 不认反斜杠转义（``\\*`` 会原样显示），只能替换掉（同 fund 插件的做法）。
    """
    return (
        text.replace("*", "＊")
        .replace("_", "＿")
        .replace("~", "～")
        .replace("`", "｀")
        .replace("#", "＃")
        .replace("!", "！")
        .replace("[", "［")
        .replace("]", "］")
        .replace("<", "＜")
        .replace(">", "＞")
    )


def _clip(text: str, limit: int) -> str:
    """按上限截断，超长时末尾留一个省略号。"""
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def build_note_markdown(note_info: dict[str, Any]) -> str:
    """把小红书图文笔记排成一条 Markdown：加粗标题 + 正文前 N 字。

    正文是用户生成内容，会有 ``*`` / ``#`` / 换行等，先做 Markdown 转义再压成单行，
    否则会破坏排版或把消息撑得很高。
    """
    title = _markdown_safe(note_info["title"].strip()) or "小红书笔记"
    desc = _markdown_safe(" ".join(note_info.get("desc", "").split()))
    lines = [f"**{title}**"]

    if desc:
        lines += ["", _clip(desc, POST_TEXT_LIMIT)]

    return "\n".join(lines)


async def _send_xiaohongshu_note(note_info: dict[str, Any]) -> None:
    """发送小红书笔记：图文笔记发一条 Markdown；视频笔记下载后另发一条。"""
    if note_info.get("pic_urls") or not note_info.get("video_url"):
        await xiaohongshu_matcher.send(MessageSegment.markdown(build_note_markdown(note_info)))
        return

    video_data = await download_video(note_info["video_url"])
    await xiaohongshu_matcher.send(MessageSegment.file_video(video_data, file_name=VIDEO_FILE_NAME))


@xiaohongshu_matcher.handle()
async def handle_xiaohongshu_message(event: QQMessageEvent, state: T_State):
    """处理小红书消息"""
    url = await _extract_xiaohongshu_url(event, state)

    if not url:
        _log_matcher_event("Xiaohongshu", event, success=False, message="未提取到笔记链接")
        await xiaohongshu_matcher.finish("未找到有效的笔记链接")

    _log_matcher_event("Xiaohongshu", event, f"{url[:50]}...", id_type="URL")

    try:
        note_info = await xiaohongshu.get_note_info(url)
        await _send_xiaohongshu_note(note_info)

    except DoubiliError as e:
        # 记录详细错误到日志
        logger.warning(f"小红书笔记获取失败: {e}")
        await xiaohongshu_matcher.finish(get_doubili_failure_message("小红书", e))
    except MatcherException:
        raise
    except Exception as e:
        # 记录详细错误到日志（包含堆栈）
        logger.opt(exception=True).error(f"处理小红书笔记失败: {e}")
        # 向用户发送友好提示
        await xiaohongshu_matcher.finish("内容处理失败，请稍后重试")


async def is_heybox_link(event: QQMessageEvent, state: T_State) -> bool:
    """检查是否为小黑盒链接（仅内容检查）

    检测阶段提取的 link_id 会存入 state["card_url"]，避免处理阶段重复解析。
    """
    message = get_plain_text(event)
    if message and any(pattern.search(message) for pattern in heybox.PATTERNS.values()):
        state["card_url"] = message
        return True
    return False


# 小黑盒消息匹配器
heybox_matcher = on_message(
    rule=Rule(_heybox_group_rule, is_heybox_link),
    priority=5,
    block=True,  # 匹配成功后阻止后续 matcher 执行,避免重复处理
)


async def _send_heybox_images(pic_urls: list[str]) -> None:
    """发送小黑盒图文的第一张图

    原图是 PNG / webp / GIF。QQ 官方文档列出的图片格式只有 png/jpg，所以 PNG、webp 走
    「本地下载 → 转 JPEG → 上传字节」（见 :func:`_fetch_image_as_jpeg`）；GIF 转成 JPEG
    会丢动画，原字节直接发。
    """
    url = pic_urls[0]
    try:
        if url.lower().endswith(".gif"):
            image = await download_media(url)
            await heybox_matcher.send(MessageSegment.file_image(image, file_name="image.gif"))
        else:
            image = await _fetch_image_as_jpeg(url)
            if image is None:
                await heybox_matcher.finish("图片下载失败")
                return
            await heybox_matcher.send(MessageSegment.file_image(image, file_name="image.jpg"))
    except MatcherException:
        raise
    except Exception as e:
        error_str = str(e)
        if "timeout" in error_str.lower() or "NetWorkError" in error_str:
            logger.warning(f"发送图片超时，但可能已发送: {e}")
        else:
            logger.opt(exception=True).error(f"发送图片失败: {e}")
            await heybox_matcher.finish("图片发送失败")


@heybox_matcher.handle()
async def handle_heybox_message(event: QQMessageEvent, state: T_State):
    """处理小黑盒消息

    图文帖：标题 + 作者 + 正文发一条文本，第一张图另发一条。
    视频帖：标题 + 作者发一条文本，视频另发一条。
    """
    message = state.get("card_url") or get_plain_text(event)
    link_id = heybox.extract_link_id(message)
    if not link_id:
        _log_matcher_event("Heybox", event, success=False, message="未提取到 link_id")
        await heybox_matcher.finish("未找到有效的小黑盒链接")

    _log_matcher_event("Heybox", event, link_id, id_type="link_id")

    try:
        post = await heybox.parse_post(link_id)
        if post.video_url:
            await _send_heybox_video_post(post)
        else:
            await _send_heybox_image_post(post)

    except DoubiliError as e:
        logger.warning(f"小黑盒帖子获取失败: {e}")
        await heybox_matcher.finish(get_doubili_failure_message("小黑盒", e))
    except MatcherException:
        raise
    except Exception as e:
        logger.opt(exception=True).error(f"处理小黑盒帖子失败: {e}")
        await heybox_matcher.finish("内容处理失败，请稍后重试")


def build_post_markdown(post: heybox.PostResult) -> str:
    """把小黑盒图文排成一条 Markdown：加粗标题 + 作者 + 正文前 N 字。

    和小红书一样先做 Markdown 转义。正文保留段落换行，但段落之间不留空行，
    否则一条消息会被撑得很高。
    """
    title = _markdown_safe(post.title.strip()) or "小黑盒帖子"
    lines = [f"**{title}**"]
    if author := _markdown_safe(post.author.strip()):
        lines += [f"作者: {author}"]
    text = "\n".join(
        line for line in _markdown_safe(post.text.strip()).splitlines() if line.strip()
    )
    if text:
        lines += ["", _clip(text, POST_TEXT_LIMIT)]
    return "\n".join(lines)


async def _send_heybox_video_post(post: heybox.PostResult) -> None:
    """视频帖：标题 + 作者发一条 Markdown，视频另发一条"""
    if post.video_duration > config.MAX_VIDEO_DURATION:
        raise VideoDurationExceededError(post.video_duration, config.MAX_VIDEO_DURATION)
    await heybox_matcher.send(MessageSegment.markdown(build_post_markdown(post)))
    await _send_heybox_video(post.video_url)


async def _send_heybox_image_post(post: heybox.PostResult) -> None:
    """图文帖：标题 + 作者 + 正文发一条 Markdown，第一张图另发一条"""
    await heybox_matcher.send(MessageSegment.markdown(build_post_markdown(post)))
    if post.pic_urls:
        await _send_heybox_images(post.pic_urls)


async def _send_heybox_video(video_url: str) -> None:
    """发送小黑盒视频"""
    video_data = await download_video(video_url)
    try:
        await heybox_matcher.finish(
            MessageSegment.file_video(video_data, file_name=VIDEO_FILE_NAME)
        )
    except MatcherException:
        raise
    except Exception as e:
        error_str = str(e)
        if "timeout" in error_str.lower() or "NetWorkError" in error_str:
            logger.warning(f"发送视频超时，但可能已发送: {e}")
        else:
            logger.opt(exception=True).error(f"发送视频失败: {e}")
            await heybox_matcher.finish("视频发送失败")
