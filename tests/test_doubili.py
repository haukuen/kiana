"""doubili 插件测试（QQ 官方适配器）。

覆盖迁移后的关键行为：链接检测走纯文本（@机器人 也能触发）、多图只发第一张、
抖音图片走「本地下载 → 转 JPEG → 上传字节」（图床直链带签名且只有 webp，
不能让腾讯服务端直接拉 URL）、视频用 file_video 字节段、slides 图文集链接能被识别。
"""

from io import BytesIO
from unittest.mock import AsyncMock

import httpx
import pytest
from nonebot.adapters.qq import Bot as QQBot, MessageSegment
from nonebug import App

from tests import qq_event_helpers as qh

DOUYIN_LINK = "https://www.douyin.com/video/7400000000000000000"
PIC_URL = "https://example.com/1.jpg"
PIC_URL_2 = "https://example.com/2.jpg"


def _bot(ctx):
    return ctx.create_bot(base=QQBot, self_id=qh.BOT_APP_ID, bot_info=qh.bot_info())


def doubili_config():
    from src.plugins.doubili import config

    return config


# ---------- 链接检测 ----------
#
# 这几个用例直接调 ``.rule()``，只验证规则命中，不触发 handler（handler 会去调平台接口）。


@pytest.mark.parametrize(
    "text",
    [
        "https://www.douyin.com/video/7400000000000000000",
        "看看这个 https://www.douyin.com/video/7400000000000000000 好看",
    ],
)
async def test_douyin_link_is_detected_in_plain_text(app: App, text: str):
    from src.plugins.doubili import douyin_matcher

    async with app.test_api() as ctx:
        assert await douyin_matcher.rule(_bot(ctx), qh.make_group_event(text), {}) is True


async def test_douyin_link_is_detected_when_bot_is_mentioned(app: App):
    """@机器人 时 str(message) 以 <@openid> 开头；检测改用纯文本后同样能命中。"""
    from src.plugins.doubili import douyin_matcher

    async with app.test_api() as ctx:
        event = qh.make_group_event(f"<@{qh.BOT_OPENID}> {DOUYIN_LINK}", mentions=qh.at_bot())

        assert await douyin_matcher.rule(_bot(ctx), event, {}) is True


async def test_plain_text_without_link_does_not_match(app: App):
    from src.plugins.doubili import douyin_matcher

    async with app.test_api() as ctx:
        assert (
            await douyin_matcher.rule(_bot(ctx), qh.make_group_event("今天天气不错"), {}) is False
        )


# ---------- 抖音 ----------


def _png_bytes() -> BytesIO:
    """一张 2x2 的 RGBA PNG，用来验证「下载后转 JPEG」这条路径。"""
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGBA", (2, 2), (255, 0, 0, 128)).save(buf, format="PNG")
    return BytesIO(buf.getvalue())


async def test_fetch_image_as_jpeg_transcodes_webp_png_to_jpeg(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """抖音图床直链带签名、要 Referer、只有 webp；QQ 官方只列了 png/jpg，
    所以必须自己带头下载再转成 JPEG。"""
    import src.plugins.doubili as doubili_module
    from src.plugins.doubili import IOS_HEADER

    seen: dict = {}

    async def fake_download(url: str, headers=None) -> BytesIO:
        seen["url"], seen["headers"] = url, headers
        return _png_bytes()

    monkeypatch.setattr(doubili_module, "download_media", fake_download)

    out = await doubili_module._fetch_image_as_jpeg(PIC_URL)

    assert out is not None
    data = out.getvalue()
    assert data[:3] == b"\xff\xd8\xff", "应该是 JPEG 文件头"
    # 抖音图床不带 Referer 会 403
    assert seen["headers"] is IOS_HEADER


async def test_fetch_image_as_jpeg_returns_none_on_download_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import src.plugins.doubili as doubili_module

    async def boom(url: str, headers=None) -> BytesIO:
        raise httpx.HTTPStatusError("403", request=None, response=None)  # type: ignore[arg-type]

    monkeypatch.setattr(doubili_module, "download_media", boom)

    assert await doubili_module._fetch_image_as_jpeg(PIC_URL) is None


async def test_douyin_empty_title_sends_first_image_only(
    app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    """无标题的图文作品不发送空标题；多图受 QQ 官方限制只发第一张，以 JPEG 字节上传。"""
    import src.plugins.doubili as doubili_module
    from src.plugins.doubili import douyin as douyin_module, douyin_matcher

    monkeypatch.setattr(
        douyin_module,
        "get_video_info",
        AsyncMock(
            return_value=douyin_module.ParseResult(
                title="", cover_url="", pic_urls=[PIC_URL, PIC_URL_2]
            )
        ),
    )
    download = AsyncMock(return_value=_png_bytes())
    monkeypatch.setattr(doubili_module, "download_media", download)

    # 同样的输入走一遍真实的转码函数，构造出期望的消息段
    expected = MessageSegment.file_image(
        await doubili_module._fetch_image_as_jpeg(PIC_URL), file_name="image.jpg"
    )
    download.reset_mock()

    async with app.test_matcher(douyin_matcher) as ctx:
        bot = _bot(ctx)
        event = qh.make_group_event(DOUYIN_LINK)

        ctx.receive_event(bot, event)
        # 无标题 → 只有图片这一条，没有空标题消息
        ctx.should_call_send(event, expected, bot=bot, result=None, exception=None)

    # 多图只下载第一张
    assert download.await_count == 1
    assert download.await_args.args[0] == PIC_URL


async def test_douyin_image_download_failure_notifies_user(
    app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    """图片拿不到时给用户一句提示，而不是静默什么都不发。"""
    import src.plugins.doubili as doubili_module
    from src.plugins.doubili import douyin as douyin_module, douyin_matcher

    monkeypatch.setattr(
        douyin_module,
        "get_video_info",
        AsyncMock(
            return_value=douyin_module.ParseResult(title="", cover_url="", pic_urls=[PIC_URL])
        ),
    )

    async def boom(url: str, headers=None) -> BytesIO:
        raise OSError("connection reset")

    monkeypatch.setattr(doubili_module, "download_media", boom)

    async with app.test_matcher(douyin_matcher) as ctx:
        bot = _bot(ctx)
        event = qh.make_group_event(DOUYIN_LINK)

        ctx.receive_event(bot, event)
        ctx.should_call_send(event, "图片下载失败", bot=bot, result=None, exception=None)


# ---------- 抖音链接类型识别 ----------


@pytest.mark.parametrize(
    "landing_url,expected",
    [
        # 图文集：抖音现在的图文作品落在 /share/slides/<id>/，以前这里漏了 slides，
        # 导致图文作品在第一道门就被拦掉、什么都不发
        (
            "https://www.iesdouyin.com/share/slides/7715288143848060842/?region=CN",
            ("slides", "7715288143848060842"),
        ),
        (
            "https://www.iesdouyin.com/share/video/7400000000000000000/?region=CN",
            ("video", "7400000000000000000"),
        ),
        ("https://www.douyin.com/note/7400000000000000001", ("note", "7400000000000000001")),
    ],
)
async def test_extract_video_info_recognises_all_content_types(
    monkeypatch: pytest.MonkeyPatch, landing_url: str, expected: tuple[str, str]
) -> None:
    from src.plugins.doubili import douyin as douyin_module

    async def fake_redirect(url: str, timeout: float = 10.0) -> str:
        return landing_url

    monkeypatch.setattr(douyin_module, "get_redirect_url", fake_redirect)

    # 真实分享文本：链接前后都有别的内容
    text = f"9.79 恶心完了# 被小美迷惑的一天  https://v.douyin.com/48LBKXiRzQk/ 复制此链接，打开抖音搜索！"
    assert await douyin_module.extract_video_info(text) == expected


def test_douyin_pattern_keeps_trailing_slash_and_covers_slides() -> None:
    """短链结尾的 "/" 要一起匹配到，否则从带参数的 URL 中间截断。"""
    from src.plugins.doubili.douyin import PATTERNS

    share = "看这个 https://v.douyin.com/48LBKXiRzQk/ 复制此链接"
    assert PATTERNS["douyin"].search(share)[0] == "https://v.douyin.com/48LBKXiRzQk/"
    assert PATTERNS["douyin"].search("https://www.douyin.com/slides/7400000000000000002")


async def test_douyin_titled_video_sends_title_before_video(
    app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    """有标题的作品先发标题，再发视频（本地字节走 file_video）。"""
    import src.plugins.doubili as doubili_module
    from src.plugins.doubili import douyin as douyin_module, douyin_matcher

    monkeypatch.setattr(
        douyin_module,
        "get_video_info",
        AsyncMock(
            return_value=douyin_module.ParseResult(
                title="视频标题", cover_url="", video_url="https://example.com/v.mp4"
            )
        ),
    )
    video = BytesIO(b"video")
    monkeypatch.setattr(doubili_module, "download_media", AsyncMock(return_value=video))

    async with app.test_matcher(douyin_matcher) as ctx:
        bot = _bot(ctx)
        event = qh.make_group_event(DOUYIN_LINK)

        ctx.receive_event(bot, event)
        ctx.should_pass_rule()
        ctx.should_call_send(event, "视频标题", bot=bot, result=None, exception=None)
        ctx.should_call_send(
            event,
            MessageSegment.file_video(video, file_name=doubili_module.VIDEO_FILE_NAME),
            bot=bot,
            result=None,
            exception=None,
        )


def test_large_video_upload_keeps_mp4_file_name() -> None:
    """超过 10MB 的视频走分片上传，文件名不能落到适配器默认的 "default"（issue #43）。"""
    from nonebot.adapters.qq import Message

    import src.plugins.doubili as doubili_module

    big = b"\0" * (10 * 1024 * 1024 + 1)
    segment = MessageSegment.file_video(big, file_name=doubili_module.VIDEO_FILE_NAME)
    media = QQBot._extract_qq_media(Message(segment))

    assert media["file_type"] == 2
    assert media["file_name"].endswith(".mp4")


# ---------- 视频大小（QQ 视频超过 30MB 会被降级成文件，issue #43） ----------

MB = 1024 * 1024


def _bit_rate(size: int, url: str, *, h265: bool = False, fmt: str = "mp4") -> dict:
    """构造一档 aweme_detail.video.bit_rate，字段取自真实接口返回。"""
    return {
        "format": fmt,
        "is_h265": int(h265),
        "play_addr": {"data_size": size, "url_list": [url]},
    }


def test_pick_video_variant_prefers_largest_h264_within_limit() -> None:
    """超限的档、dash 分离流都跳过；能放下时 H.264 优先于更大的 H.265。"""
    from src.plugins.doubili.douyin import pick_video_variant

    video = {
        "bit_rate": [
            _bit_rate(49 * MB, "1080p"),
            _bit_rate(27 * MB, "dash", fmt="dash"),
            _bit_rate(26 * MB, "h265", h265=True),
            _bit_rate(25 * MB, "540p"),
            _bit_rate(19 * MB, "low"),
        ]
    }

    assert pick_video_variant(video, 28 * MB) == ("540p", 25 * MB)


def test_pick_video_variant_falls_back_to_h265_and_reports_min_size() -> None:
    from src.plugins.doubili.douyin import pick_video_variant

    only_h265 = {"bit_rate": [_bit_rate(40 * MB, "big"), _bit_rate(20 * MB, "h265", h265=True)]}
    assert pick_video_variant(only_h265, 28 * MB) == ("h265", 20 * MB)

    # 都超限：url 为空，带回最小一档的大小供提示
    too_big = {"bit_rate": [_bit_rate(60 * MB, "a"), _bit_rate(40 * MB, "b")]}
    assert pick_video_variant(too_big, 28 * MB) == ("", 40 * MB)

    # 网页兜底解析没有 bit_rate
    assert pick_video_variant({}, 28 * MB) == ("", 0)


async def test_douyin_oversized_video_is_rejected_before_download(
    app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    """每档都超限时不下载、不发文件，直接提示。"""
    import src.plugins.doubili as doubili_module
    from src.plugins.doubili import douyin as douyin_module, douyin_matcher

    monkeypatch.setattr(
        douyin_module,
        "get_video_info",
        AsyncMock(
            return_value=douyin_module.ParseResult(
                title="",
                cover_url="",
                video_url="https://example.com/v.mp4",
                video_size=doubili_config().MAX_VIDEO_SIZE + 1,
            )
        ),
    )
    download = AsyncMock()
    monkeypatch.setattr(doubili_module, "download_media", download)
    limit_mb = doubili_config().MAX_VIDEO_SIZE / MB

    async with app.test_matcher(douyin_matcher) as ctx:
        bot = _bot(ctx)
        event = qh.make_group_event(DOUYIN_LINK)

        ctx.receive_event(bot, event)
        ctx.should_call_send(
            event, f"视频大小超过 {limit_mb:.1f}MB，无法发送", bot=bot, result=None, exception=None
        )

    download.assert_not_awaited()


# 下载前拿不到大小的（小红书、抖音网页兜底）只能下载时卡。下面几个用例走真实的 httpx 流式读取，
# 只把传输层换成 MockTransport。


class _StreamBody:
    """分块吐出响应体，并记下被读走了几块。"""

    def __init__(self, *chunks: bytes) -> None:
        self.chunks = chunks
        self.sent = 0

    async def __aiter__(self):
        for chunk in self.chunks:
            self.sent += 1
            yield chunk


def _serve(monkeypatch: pytest.MonkeyPatch, response: httpx.Response) -> None:
    """让 doubili 的下载请求都拿到这个响应。"""
    import src.plugins.doubili as doubili_module

    def client_factory(**kwargs) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response), **kwargs)

    monkeypatch.setattr(doubili_module, "AsyncClient", client_factory)


async def test_download_video_stops_reading_once_over_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """服务端没报大小时边收边数，一超限就断开，后面的内容不再读进内存。"""
    import src.plugins.doubili as doubili_module
    from src.plugins.doubili.exceptions import VideoSizeExceededError

    monkeypatch.setattr(doubili_config(), "MAX_VIDEO_SIZE", 8)
    body = _StreamBody(b"1234", b"5678", b"9", b"x" * 1024, b"y" * 1024)
    _serve(monkeypatch, httpx.Response(200, content=body))

    with pytest.raises(VideoSizeExceededError):
        await doubili_module.download_video("https://example.com/v.mp4")

    assert body.sent == 3, "超限后不应继续读取"


async def test_download_video_rejects_declared_oversize_without_reading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """服务端报的 Content-Length 已经超限时，一个字节都不收。"""
    import src.plugins.doubili as doubili_module
    from src.plugins.doubili.exceptions import VideoSizeExceededError

    monkeypatch.setattr(doubili_config(), "MAX_VIDEO_SIZE", 8)
    body = _StreamBody(b"123456789")
    _serve(monkeypatch, httpx.Response(200, headers={"Content-Length": "9"}, content=body))

    with pytest.raises(VideoSizeExceededError):
        await doubili_module.download_video("https://example.com/v.mp4")

    assert body.sent == 0


async def test_download_video_accepts_size_at_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    import src.plugins.doubili as doubili_module

    monkeypatch.setattr(doubili_config(), "MAX_VIDEO_SIZE", 8)
    _serve(monkeypatch, httpx.Response(200, content=_StreamBody(b"1234", b"5678")))

    video = await doubili_module.download_video("https://example.com/v.mp4")

    # 从头可读：图片转码（PIL）是直接 read 这个流的
    assert video.read() == b"12345678"


async def test_download_media_without_limit_reads_everything(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """图片不设上限：MAX_VIDEO_SIZE 只管视频。"""
    import src.plugins.doubili as doubili_module

    monkeypatch.setattr(doubili_config(), "MAX_VIDEO_SIZE", 8)
    _serve(monkeypatch, httpx.Response(200, content=_StreamBody(b"x" * 100, b"y" * 100)))

    image = await doubili_module.download_media("https://example.com/1.jpg")

    assert image.getvalue() == b"x" * 100 + b"y" * 100


async def test_download_media_raises_on_http_error(monkeypatch: pytest.MonkeyPatch) -> None:
    import src.plugins.doubili as doubili_module

    _serve(monkeypatch, httpx.Response(403, content=b"forbidden"))

    with pytest.raises(httpx.HTTPStatusError):
        await doubili_module.download_media("https://example.com/1.jpg")


# ---------- 小红书 ----------


async def test_xiaohongshu_sends_text_then_first_image(
    app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    """小红书笔记：标题+作者发一条文本，多图只发第一张。"""
    from src.plugins.doubili import xiaohongshu as xhs_module, xiaohongshu_matcher

    monkeypatch.setattr(doubili_config(), "xiaohongshu_cookie", "test-cookie", raising=False)
    monkeypatch.setattr(
        xhs_module,
        "get_note_info",
        AsyncMock(
            return_value={
                "title": "笔记标题",
                "author": "作者",
                "pic_urls": [PIC_URL, PIC_URL_2],
            }
        ),
    )

    async with app.test_matcher(xiaohongshu_matcher) as ctx:
        bot = _bot(ctx)
        event = qh.make_group_event("https://www.xiaohongshu.com/explore/abc123")

        ctx.receive_event(bot, event)
        ctx.should_pass_rule()
        ctx.should_call_send(event, "笔记标题\n作者: 作者", bot=bot, result=None, exception=None)
        ctx.should_call_send(
            event, MessageSegment.image(PIC_URL), bot=bot, result=None, exception=None
        )


async def test_xiaohongshu_requires_cookie(app: App, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.plugins.doubili import xiaohongshu_matcher

    monkeypatch.setattr(doubili_config(), "xiaohongshu_cookie", "", raising=False)

    async with app.test_matcher(xiaohongshu_matcher) as ctx:
        bot = _bot(ctx)
        event = qh.make_group_event("https://www.xiaohongshu.com/explore/abc123")

        ctx.receive_event(bot, event)
        ctx.should_pass_rule()
        ctx.should_call_send(
            event,
            "未配置小红书 cookie，无法解析笔记内容",
            bot=bot,
            result=None,
            exception=None,
        )


def doubili_config():
    from src.plugins.doubili import config

    return config
