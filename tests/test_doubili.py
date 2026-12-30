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

    out = await doubili_module._fetch_image_as_jpeg(PIC_URL, headers=IOS_HEADER)

    assert out is not None
    data = out.getvalue()
    assert data[:3] == b"\xff\xd8\xff", "应该是 JPEG 文件头"
    # 抖音图床不带 Referer 会 403
    assert seen["headers"] is IOS_HEADER


async def test_fetch_image_as_jpeg_returns_none_on_download_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import src.plugins.doubili as doubili_module
    from src.plugins.doubili import IOS_HEADER

    async def boom(url: str, headers=None) -> BytesIO:
        raise httpx.HTTPStatusError("403", request=None, response=None)  # type: ignore[arg-type]

    monkeypatch.setattr(doubili_module, "download_media", boom)

    assert await doubili_module._fetch_image_as_jpeg(PIC_URL, headers=IOS_HEADER) is None


async def test_douyin_empty_title_sends_first_image_only(
    app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    """无标题的图文作品不发送空标题；多图受 QQ 官方限制只发第一张，以 JPEG 字节上传。"""
    import src.plugins.doubili as doubili_module
    from src.plugins.doubili import IOS_HEADER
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
        await doubili_module._fetch_image_as_jpeg(PIC_URL, headers=IOS_HEADER),
        file_name="image.jpg",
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
    text = "9.79 恶心完了# 被小美迷惑的一天  https://v.douyin.com/48LBKXiRzQk/ 复制此链接，打开抖音搜索！"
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

XHS_LINK = "https://www.xiaohongshu.com/explore/abc123"


def _xhs_note(**overrides) -> dict:
    note = {
        "title": "笔记标题",
        "desc": "正文内容",
        "author": "作者",
        "url": XHS_LINK,
        "pic_urls": [PIC_URL, PIC_URL_2],
    }
    return {**note, **overrides}


async def test_xiaohongshu_sends_one_markdown_with_title_and_desc(
    app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    """图文笔记只发一条 Markdown：加粗标题 + 正文，不带图片，不再「文字一条 + 图片一条」。"""
    from src.plugins.doubili import xiaohongshu as xhs_module, xiaohongshu_matcher

    monkeypatch.setattr(xhs_module, "get_note_info", AsyncMock(return_value=_xhs_note()))

    async with app.test_matcher(xiaohongshu_matcher) as ctx:
        bot = _bot(ctx)
        event = qh.make_group_event(XHS_LINK)

        ctx.receive_event(bot, event)
        ctx.should_pass_rule()
        ctx.should_call_send(
            event,
            MessageSegment.markdown("**笔记标题**\n\n正文内容"),
            bot=bot,
            result=None,
            exception=None,
        )


def test_note_markdown_clips_desc_at_limit() -> None:
    """正文截到 250 字；笔记里的图片不进消息。"""
    import src.plugins.doubili as doubili_module

    md = doubili_module.build_note_markdown(
        _xhs_note(desc="文" * 400, pic_urls=[f"https://example.com/{i}.jpg" for i in range(12)])
    )

    assert md == "**笔记标题**\n\n" + "文" * 249 + "…"


def test_note_markdown_escapes_user_content() -> None:
    """标题和正文是 UGC：* # ! [ ] < 这类字符会被 QQ Markdown 当语法，
    且 QQ 不认反斜杠转义，必须替换掉，否则排版会乱。"""
    import src.plugins.doubili as doubili_module

    md = doubili_module.build_note_markdown(
        _xhs_note(title="# 标题*[x]*", desc="第一行 <b>![y](u)\n第二行 _z_")
    )

    # 整个标题（含替换后的字符）都在加粗里，没有裸露的语法字符
    assert md.startswith("**＃ 标题＊［x］＊**")
    assert "*[" not in md.replace("**", "")
    # 消息里已经没有我们自己的图片语法，任何 ![ 都只能是 UGC 漏出来的
    assert "![" not in md
    assert "第一行 ＜b＞！［y］(u) 第二行 ＿z＿" in md
    # 正文压成单行：整条消息只有「标题」和「正文」两个段落
    assert len(md.split("\n\n")) == 2


def test_note_markdown_handles_empty_title_and_desc() -> None:
    """无标题用兜底文案；无正文就不留空段落。"""
    import src.plugins.doubili as doubili_module

    assert (
        doubili_module.build_note_markdown(_xhs_note(title="", desc="", pic_urls=[PIC_URL]))
        == "**小红书笔记**"
    )


async def test_xiaohongshu_video_note_still_sends_video(
    app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    """视频笔记没有图可排进 Markdown，照旧下载后发视频。"""
    import src.plugins.doubili as doubili_module
    from src.plugins.doubili import xiaohongshu as xhs_module, xiaohongshu_matcher

    monkeypatch.setattr(
        xhs_module,
        "get_note_info",
        AsyncMock(return_value=_xhs_note(pic_urls=[], video_url="https://example.com/v.mp4")),
    )
    video = BytesIO(b"mp4data")
    download = AsyncMock(return_value=video)
    monkeypatch.setattr(doubili_module, "download_video", download)

    async with app.test_matcher(xiaohongshu_matcher) as ctx:
        bot = _bot(ctx)
        event = qh.make_group_event(XHS_LINK)

        ctx.receive_event(bot, event)
        ctx.should_pass_rule()
        ctx.should_call_send(
            event,
            MessageSegment.file_video(video, file_name=doubili_module.VIDEO_FILE_NAME),
            bot=bot,
            result=None,
            exception=None,
        )

    download.assert_awaited_once_with("https://example.com/v.mp4")


def test_xiaohongshu_initial_state_tolerates_js_literals() -> None:
    """页面里的 __INITIAL_STATE__ 是 JS 字面量：有 undefined、new Set([])、new Map([[k, v]])，
    直接 json.loads 会挂（线上就是这个报错）。"""
    from src.plugins.doubili.xiaohongshu import XiaoHongShuParser

    state_js = (
        '{"a":undefined,"b":new Set([]),"c":new Map([["k","v"]]),'
        '"note":{"noteDetailMap":{"n1":{"note":{"title":"t","desc":"d","type":"normal",'
        '"imageList":[{"urlDefault":"http://img/1.webp"}],"user":{"nickname":"u"}}}}},'
        '"noteFeedback":{"pendingNoteIds":new Set([])}}'
    )
    html = f"<html><script>window.__INITIAL_STATE__={state_js}</script></html>"

    state = XiaoHongShuParser()._parse_initial_state(html)

    assert state["a"] is None
    assert state["b"] == []
    assert state["c"] == [["k", "v"]]
    note = state["note"]["noteDetailMap"]["n1"]["note"]
    assert note["title"] == "t"
    assert note["imageList"][0]["urlDefault"] == "http://img/1.webp"


# ---------- 小黑盒 ----------


HEYBOX_SHARE = (
    "https://api.xiaoheihe.cn/v3/bbs/app/api/web/share?h_camp=link&h_src=YXBwX3NoYXJl"
    "&link_id=b9f4730b14b2&new_post_share_style_v2=1"
)
# 真机抓到的卡片文本：URL 以纯文本出现在 text 段里
HEYBOX_CARD = f"[卡片消息] 图文H5\n摘要: [分享]某帖子\ntag: 小黑盒\ntitle: 某帖子\ndesc: 下载小黑盒查看更多精彩内容\njump_url: {HEYBOX_SHARE}"


@pytest.mark.parametrize(
    "text",
    [
        HEYBOX_CARD,
        f"看看这个 {HEYBOX_SHARE} 好玩",
        "https://www.xiaoheihe.cn/app/bbs/link/c1ac730abc02",
    ],
)
async def test_heybox_link_is_detected_in_plain_text(app: App, text: str):
    from src.plugins.doubili import heybox_matcher

    async with app.test_api() as ctx:
        assert await heybox_matcher.rule(_bot(ctx), qh.make_group_event(text), {}) is True


async def test_heybox_link_with_html_escaped_ampersand_is_detected(app: App):
    """卡片文本里的 & 可能被转义成 &amp;，extract_link_id 要先 unescape。"""
    from src.plugins.doubili import heybox_matcher
    from src.plugins.doubili.heybox import extract_link_id

    text = HEYBOX_CARD.replace("&h_src", "&amp;h_src").replace("&link_id", "&amp;link_id")
    assert extract_link_id(text) == "b9f4730b14b2"

    async with app.test_api() as ctx:
        assert await heybox_matcher.rule(_bot(ctx), qh.make_group_event(text), {}) is True


async def test_plain_text_without_heybox_link_does_not_match(app: App):
    from src.plugins.doubili import heybox_matcher

    async with app.test_api() as ctx:
        assert (
            await heybox_matcher.rule(_bot(ctx), qh.make_group_event("今天天气不错"), {}) is False
        )


def test_extract_link_id_variants() -> None:
    from src.plugins.doubili.heybox import extract_link_id

    assert extract_link_id("") == ""
    assert extract_link_id("no link here") == ""
    assert extract_link_id(HEYBOX_SHARE) == "b9f4730b14b2"
    assert (
        extract_link_id("https://www.xiaoheihe.cn/app/bbs/link/c1ac730abc02?x=1") == "c1ac730abc02"
    )


def test_clean_image_url_strips_thumb_and_qiniu_params() -> None:
    from src.plugins.doubili.heybox import clean_image_url

    base = "https://imgheybox1.max-c.com/web/bbs/2026/12/22/abc"
    assert clean_image_url(f"{base}/thumb.png") == base
    assert clean_image_url(f"{base}.gif?imageMogr2/thumbnail/100x") == f"{base}.gif"
    assert clean_image_url(f"{base}.webp") == f"{base}.webp"
    assert clean_image_url("") == ""


def test_parse_blocks_takes_images_from_img_blocks_only() -> None:
    """图文帖的 text 是 JSON 块数组：html 块是正文（内含 <img> 占位），img 块是图片本身。
    每张图在两处都出现且域名不同，只能从 img 块取，否则会翻倍。"""
    import json

    from src.plugins.doubili.heybox import _parse_blocks

    img_a = "https://imgheybox1.max-c.com/web/bbs/a/thumb.png"
    img_b = "https://imgheybox1.max-c.com/web/bbs/b.gif?imageMogr2/x"
    blocks = [
        {
            "type": "html",
            "text": "<p>第一段[cube_流口水]</p><p><b>加粗</b>文字</p>"
            '<p><img data-original="https://imgheybox.max-c.com/web/bbs/a/thumb.png" data-type="image"/></p>'
            '<p><img class="mention-game" data-type="game_card"/></p>',
        },
        {"type": "img", "url": img_a, "width": "10", "height": "10"},
        {"type": "html", "text": '<p>第二段 <a href="heybox://x">链接文字</a></p>'},
        {"type": "img", "url": img_b, "width": "10", "height": "10"},
        {"type": "img", "url": img_a, "width": "10", "height": "10"},  # 重复
    ]
    text, images = _parse_blocks(json.dumps(blocks, ensure_ascii=False))
    assert images == [
        "https://imgheybox1.max-c.com/web/bbs/a",
        "https://imgheybox1.max-c.com/web/bbs/b.gif",
    ]
    assert "第一段" in text and "cube_" not in text
    assert "加粗文字" in text and "<" not in text
    assert "链接文字" in text and "heybox://" not in text


def test_parse_blocks_handles_plain_text_and_bad_json() -> None:
    from src.plugins.doubili.heybox import _parse_blocks

    # 视频帖的 text 就是纯文本
    assert _parse_blocks("▌倾楸决弈 · 青枰\n寻闲方寸") == ("▌倾楸决弈 · 青枰\n寻闲方寸", [])
    assert _parse_blocks("") == ("", [])
    assert _parse_blocks("not json [") == ("not json [", [])
    assert _parse_blocks('{"text": "x"}') == ('{"text": "x"}', [])


def test_get_web_signature_shape() -> None:
    from src.plugins.doubili.heybox import get_web_signature

    sig = get_web_signature("/bbs/app/link/tree")
    assert set(sig) == {"hkey", "_time", "nonce"}
    assert len(sig["hkey"]) == 7
    assert len(sig["nonce"]) == 32
    assert sig["_time"].isdigit()


def test_post_markdown_clips_text_at_limit() -> None:
    """正文截到 250 字，和小红书同一个上限；标题 / 作者在截断之外。"""
    import src.plugins.doubili as doubili_module
    from src.plugins.doubili import heybox as heybox_module

    md = doubili_module.build_post_markdown(
        heybox_module.PostResult(title="帖子标题", author="作者", text="文" * 400)
    )

    assert md == "**帖子标题**\n作者: 作者\n\n" + "文" * 249 + "…"
    assert doubili_module.POST_TEXT_LIMIT == 250


def test_post_markdown_escapes_ugc_and_drops_blank_lines() -> None:
    """正文是 UGC：Markdown 语法字符替换成全角；段落之间不留空行，免得消息被撑得很高。"""
    import src.plugins.doubili as doubili_module
    from src.plugins.doubili import heybox as heybox_module

    md = doubili_module.build_post_markdown(
        heybox_module.PostResult(
            title="# 标题*[x]*", author="up_name", text="第一段 <b>![y](u)\n\n\n第二段 _z_\n\n"
        )
    )

    assert md.startswith("**＃ 标题＊［x］＊**\n作者: up＿name\n\n")
    assert "第一段 ＜b＞！［y］(u)\n第二段 ＿z＿" == md.split("\n\n", 1)[1]
    assert "\n\n\n" not in md


async def test_heybox_image_post_sends_markdown_then_first_image(
    app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    """图文帖：标题+作者+正文发一条 Markdown，多图只发第一张，PNG 转成 JPEG 字节上传。"""
    import src.plugins.doubili as doubili_module
    from src.plugins.doubili import heybox as heybox_module, heybox_matcher

    monkeypatch.setattr(
        heybox_module,
        "parse_post",
        AsyncMock(
            return_value=heybox_module.PostResult(
                title="帖子标题",
                author="作者",
                text="第一段\n\n第二段",
                pic_urls=["https://imgheybox1.max-c.com/web/bbs/a.png", "https://x/b.png"],
            )
        ),
    )
    download = AsyncMock(return_value=_png_bytes())
    monkeypatch.setattr(doubili_module, "download_media", download)
    expected_image = MessageSegment.file_image(
        await doubili_module._fetch_image_as_jpeg("https://x/any.png"), file_name="image.jpg"
    )
    download.reset_mock()

    async with app.test_matcher(heybox_matcher) as ctx:
        bot = _bot(ctx)
        event = qh.make_group_event(HEYBOX_CARD)

        ctx.receive_event(bot, event)
        ctx.should_pass_rule()
        ctx.should_call_send(
            event,
            MessageSegment.markdown("**帖子标题**\n作者: 作者\n\n第一段\n第二段"),
            bot=bot,
            result=None,
            exception=None,
        )
        ctx.should_call_send(event, expected_image, bot=bot, result=None, exception=None)

    assert download.await_count == 1
    assert download.await_args.args[0] == "https://imgheybox1.max-c.com/web/bbs/a.png"


async def test_heybox_gif_is_sent_as_is_without_transcoding(
    app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GIF 转 JPEG 会丢动画，原字节直接发。"""
    import src.plugins.doubili as doubili_module
    from src.plugins.doubili import heybox as heybox_module, heybox_matcher

    gif = BytesIO(b"GIF89a\x01\x00\x01\x00\x00\x00\x00;")
    monkeypatch.setattr(
        heybox_module,
        "parse_post",
        AsyncMock(
            return_value=heybox_module.PostResult(title="t", text="", pic_urls=["https://x/a.gif"])
        ),
    )
    monkeypatch.setattr(
        doubili_module, "download_media", AsyncMock(return_value=BytesIO(gif.getvalue()))
    )

    async with app.test_matcher(heybox_matcher) as ctx:
        bot = _bot(ctx)
        event = qh.make_group_event(HEYBOX_SHARE)

        ctx.receive_event(bot, event)
        ctx.should_call_send(
            event, MessageSegment.markdown("**t**"), bot=bot, result=None, exception=None
        )
        ctx.should_call_send(
            event,
            MessageSegment.file_image(BytesIO(gif.getvalue()), file_name="image.gif"),
            bot=bot,
            result=None,
            exception=None,
        )


async def test_heybox_long_text_is_truncated(app: App, monkeypatch: pytest.MonkeyPatch) -> None:
    """正文超过 250 字截断，和小红书一致。"""
    import src.plugins.doubili as doubili_module
    from src.plugins.doubili import heybox as heybox_module, heybox_matcher

    monkeypatch.setattr(
        heybox_module,
        "parse_post",
        AsyncMock(return_value=heybox_module.PostResult(title="t", text="字" * 1000, pic_urls=[])),
    )
    async with app.test_matcher(heybox_matcher) as ctx:
        bot = _bot(ctx)
        event = qh.make_group_event(HEYBOX_SHARE)

        ctx.receive_event(bot, event)
        ctx.should_call_send(
            event,
            MessageSegment.markdown("**t**\n\n" + "字" * 249 + "…"),
            bot=bot,
            result=None,
            exception=None,
        )


async def test_heybox_video_post_sends_markdown_then_video(
    app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    import src.plugins.doubili as doubili_module
    from src.plugins.doubili import heybox as heybox_module, heybox_matcher

    monkeypatch.setattr(
        heybox_module,
        "parse_post",
        AsyncMock(
            return_value=heybox_module.PostResult(
                title="视频标题",
                author="up",
                text="",
                video_url="https://videoheybox.max-c.com/x.mp4?auth=1",
                video_duration=14,
            )
        ),
    )
    video = BytesIO(b"\x00\x00\x00\x18ftypmp42")
    monkeypatch.setattr(doubili_module, "download_video", AsyncMock(return_value=video))

    async with app.test_matcher(heybox_matcher) as ctx:
        bot = _bot(ctx)
        event = qh.make_group_event(HEYBOX_SHARE)

        ctx.receive_event(bot, event)
        ctx.should_call_send(
            event,
            MessageSegment.markdown("**视频标题**\n作者: up"),
            bot=bot,
            result=None,
            exception=None,
        )
        ctx.should_call_send(
            event,
            MessageSegment.file_video(video, file_name="video.mp4"),
            bot=bot,
            result=None,
            exception=None,
        )


async def test_heybox_long_video_is_sent(
    app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    import src.plugins.doubili as doubili_module
    from src.plugins.doubili import heybox as heybox_module, heybox_matcher

    monkeypatch.setattr(
        heybox_module,
        "parse_post",
        AsyncMock(
            return_value=heybox_module.PostResult(
                title="t", video_url="https://x/v.mp4", video_duration=9999
            )
        ),
    )
    video = BytesIO(b"\x00\x00\x00\x18ftypmp42")
    download = AsyncMock(return_value=video)
    monkeypatch.setattr(doubili_module, "download_video", download)

    async with app.test_matcher(heybox_matcher) as ctx:
        bot = _bot(ctx)
        event = qh.make_group_event(HEYBOX_SHARE)

        ctx.receive_event(bot, event)
        ctx.should_call_send(
            event, MessageSegment.markdown("**t**"), bot=bot, result=None, exception=None
        )
        ctx.should_call_send(
            event,
            MessageSegment.file_video(video, file_name="video.mp4"),
            bot=bot,
            result=None,
            exception=None,
        )
    assert download.await_count == 1


async def test_heybox_captcha_is_reported_without_retry(
    app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    """触发风控时接口返回 show_captcha，不能重试，直接告诉用户。"""
    import httpx

    from src.plugins.doubili import heybox as heybox_module, heybox_matcher

    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"status": "show_captcha", "msg": ""})

    original = heybox_module.AsyncClient
    monkeypatch.setattr(
        heybox_module,
        "AsyncClient",
        lambda **kw: original(transport=httpx.MockTransport(handler), **kw),
    )

    async with app.test_matcher(heybox_matcher) as ctx:
        bot = _bot(ctx)
        event = qh.make_group_event(HEYBOX_SHARE)

        ctx.receive_event(bot, event)
        ctx.should_call_send(
            event, "小黑盒内容获取失败，请稍后重试", bot=bot, result=None, exception=None
        )
    assert calls == 1


async def test_fetch_link_tree_rejects_failed_status(monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    from src.plugins.doubili import heybox as heybox_module
    from src.plugins.doubili.exceptions import APIError, ParseError

    # 在最外层取一次原始 AsyncClient，否则第二次 run() 会拿到上一次已经包了 transport 的版本
    original = heybox_module.AsyncClient

    async def run(payload, status_code=200):
        monkeypatch.setattr(
            heybox_module,
            "AsyncClient",
            lambda **kw: original(
                transport=httpx.MockTransport(lambda r: httpx.Response(status_code, json=payload)),
                **kw,
            ),
        )
        return await heybox_module.fetch_link_tree("abc")

    with pytest.raises(APIError, match="帖子参数异常"):
        await run({"status": "failed", "msg": "帖子参数异常"})
    with pytest.raises(APIError, match="HTTP 500"):
        await run({}, 500)
    with pytest.raises(APIError, match="状态异常"):
        await run({"status": "login"})
    with pytest.raises(ParseError, match="缺少 link"):
        await run({"status": "ok", "result": {}})
    result = await run({"status": "ok", "result": {"link": {"title": "x"}}})
    assert result["link"]["title"] == "x"


def test_parse_post_video_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    """视频帖的 video_url 等字段平铺在 link 上，has_video=1 时不去 text 里挖图。"""
    import asyncio

    from src.plugins.doubili import heybox as heybox_module

    async def fake_tree(link_id: str) -> dict:
        return {
            "link": {
                "has_video": 1,
                "title": "寻闲方寸",
                "text": "▌倾楸决弈 · 青枰\n寻闲方寸，忘忧橘中",
                "video_url": "https://videoheybox.max-c.com/x.mp4?auth=1",
                "video_duration": 14,
                "video_width": 1080,
                "video_height": 1920,
                "user": {"username": "原神"},
            }
        }

    monkeypatch.setattr(heybox_module, "fetch_link_tree", fake_tree)
    post = asyncio.run(heybox_module.parse_post("c1ac730abc02"))
    assert post.video_url.endswith("auth=1")
    assert post.video_duration == 14 and post.video_width == 1080 and post.video_height == 1920
    assert post.author == "原神" and post.pic_urls == []
    assert post.text == "▌倾楸决弈 · 青枰\n寻闲方寸，忘忧橘中"
