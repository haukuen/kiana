"""doubili 插件抖音消息处理测试"""

from io import BytesIO
from unittest.mock import AsyncMock

import pytest
from nonebot.adapters.onebot.v11 import Bot, Message, MessageSegment
from nonebug import App

from tests.group_event_helpers import expect_bot_not_muted, make_group_event

DOUYIN_LINK = "https://www.douyin.com/video/7400000000000000000"
PIC_URL = "https://example.com/1.jpg"


@pytest.mark.asyncio
async def test_douyin_empty_title_sends_images_without_title_message(
    app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    """无标题的图文作品不发送空标题消息，直接发送图片。"""
    from src.plugins.doubili import douyin as douyin_module, douyin_matcher

    monkeypatch.setattr(
        douyin_module,
        "get_video_info",
        AsyncMock(
            return_value=douyin_module.ParseResult(title="", cover_url="", pic_urls=[PIC_URL])
        ),
    )

    async with app.test_matcher(douyin_matcher) as ctx:
        bot = ctx.create_bot(base=Bot, self_id="987654321")
        event = make_group_event(DOUYIN_LINK)

        expect_bot_not_muted(ctx)
        ctx.receive_event(bot, event)
        ctx.should_pass_rule()
        ctx.should_call_api(
            "send_group_forward_msg",
            {
                "group_id": 200001,
                "messages": [
                    {
                        "type": "node",
                        "data": {
                            "name": "",
                            "uin": "987654321",
                            "content": Message(MessageSegment.image(PIC_URL)),
                        },
                    }
                ],
            },
            result={"message_id": 100},
        )


@pytest.mark.asyncio
async def test_douyin_titled_video_sends_title_before_video(
    app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    """有标题的作品先发标题，再发视频。"""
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
    monkeypatch.setattr(doubili_module, "download_media", AsyncMock(return_value=BytesIO(b"video")))

    async with app.test_matcher(douyin_matcher) as ctx:
        bot = ctx.create_bot(base=Bot, self_id="987654321")
        event = make_group_event(DOUYIN_LINK)

        expect_bot_not_muted(ctx)
        ctx.receive_event(bot, event)
        ctx.should_pass_rule()
        ctx.should_call_send(event, "视频标题", result={"message_id": 100})
        ctx.should_call_send(
            event, MessageSegment.video(BytesIO(b"video")), result={"message_id": 101}
        )
