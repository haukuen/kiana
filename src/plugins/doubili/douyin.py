import asyncio
import json
import re
from dataclasses import dataclass
from typing import Any

from httpx import AsyncClient
from nonebot import get_plugin_config, logger

from .config import Config
from .exceptions import ParseError, VideoFetchError

config = get_plugin_config(Config)


@dataclass
class ParseResult:
    """解析结果"""

    title: str
    cover_url: str
    video_url: str = ""
    duration_ms: int = 0
    video_size: int = 0  # 字节，0 表示接口没给大小
    pic_urls: list[str] | None = None
    dynamic_urls: list[str] | None = None
    author: str = ""


IOS_HEADER = {
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.douyin.com/",
    "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 15_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/15.0 Mobile/15E148 Safari/604.1",
}

ANDROID_HEADER = {
    "User-Agent": "Mozilla/5.0 (Linux; Android 11; Redmi K30 Pro) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/89.0.4389.72 Mobile Safari/537.36",
}

OPEN_DOUYIN_HEADER = {
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/90.0.4430.212 Safari/537.36",
    "Origin": "https://open.douyin.com",
    "Referer": "https://open.douyin.com/",
}

AWEME_DETAIL_URL = "https://www.douyin.com/aweme/v1/web/aweme/detail/"

DETAIL_RETRY_DELAYS = (0.5, 1.0)

# 匹配抖音链接的模式。
# 短链结尾的 "/" 一起吃掉，否则从带参数的 URL 中间截断；类型与下游 parse_share_url 保持一致。
PATTERNS = {
    "douyin": re.compile(
        r"https?://(?:v\.douyin\.com/[A-Za-z\d_-]+/?|www\.douyin\.com/(?:slides|video|note)/\d+)"
    ),
}


async def fetch_aweme_detail(video_id: str) -> dict[str, Any]:
    """通过抖音 open 通道获取作品详情

    2026-09 起 PC Web 接口部署了 Argus 安全网关，对缺少真实浏览器设备
    指纹(Uifid)的请求按概率返回 403；使用 open.douyin.com 来源的最小参数
    请求可绕开该校验，偶发 403 再以紧凑退避重试兜底。

    Args:
        video_id: 作品 ID

    Returns:
        作品的 aweme_detail 字典

    Raises:
        ValueError: 重试后仍失败或响应中缺少作品信息
    """
    params = {"aweme_id": video_id, "aid": "6383"}
    async with AsyncClient(timeout=config.HTTP_TIMEOUT) as client:
        for attempt, delay in enumerate((*DETAIL_RETRY_DELAYS, None), start=1):
            response = await client.get(AWEME_DETAIL_URL, params=params, headers=OPEN_DOUYIN_HEADER)
            if response.status_code != 200:
                if delay is None:
                    raise ValueError(f"Web API 返回 {response.status_code}: {response.text[:80]}")
                logger.debug(
                    f"Web API 第 {attempt} 次请求被拦截({response.status_code})，{delay}s 后重试"
                )
                await asyncio.sleep(delay)
                continue

            if not response.text:
                raise ValueError("Web API 返回空响应")
            data = response.json()
            if data.get("status_code") != 0:
                raise ValueError(f"Web API 返回错误: {data.get('status_msg', '未知错误')}")
            if not data.get("aweme_detail"):
                raise ValueError("Web API 响应缺少 aweme_detail")
            return data["aweme_detail"]

    # 重试次数耗尽仍未成功时走到这里
    raise ValueError("Web API 请求失败，请稍后重试")


def pick_video_variant(video: dict[str, Any], max_size: int) -> tuple[str, int]:
    """从作品的多档码率里挑一档不超过 max_size 的 mp4

    QQ 官方视频超过 30MB 会被降级成文件发送（issue #43）。抖音同一作品在
    ``bit_rate`` 里有多档清晰度，每档带准确的 ``data_size``，下载前就能挑。
    H.265 在 QQ 各端的播放兼容性没验证过，所以优先 H.264，同编码里取最大的一档。

    Args:
        video: aweme_detail 里的 video 字典
        max_size: 大小上限（字节）

    Returns:
        (url, data_size)。没有码率档时返回 ("", 0)；
        有但都超限时 url 为空、data_size 为最小一档的大小，供调用方提示超限。
    """
    variants: list[tuple[int, bool, str]] = []
    for item in video.get("bit_rate") or []:
        addr = item.get("play_addr") or {}
        size = int(addr.get("data_size") or 0)
        urls = addr.get("url_list") or []
        # dash 档是分离的音视频流，不能直接当 mp4 发
        if item.get("format", "mp4") != "mp4" or not size or not urls:
            continue
        variants.append((size, bool(item.get("is_h265")), urls[0]))

    if not variants:
        return "", 0
    fitting = [v for v in variants if v[0] <= max_size]
    if not fitting:
        return "", min(v[0] for v in variants)
    size, _, url = max(fitting, key=lambda v: (not v[1], v[0]))
    return url, size


class DouyinParser:
    def __init__(self):
        self.ios_headers = IOS_HEADER.copy()
        self.android_headers = {"Accept": "application/json, text/plain, */*", **ANDROID_HEADER}

    def _build_iesdouyin_url(self, _type: str, video_id: str) -> str:
        return f"https://www.iesdouyin.com/share/{_type}/{video_id}"

    def _build_m_douyin_url(self, _type: str, video_id: str) -> str:
        return f"https://m.douyin.com/share/{_type}/{video_id}"

    async def get_video_info(self, video_id: str) -> dict:
        """获取抖音视频信息

        Args:
            video_id: 视频 ID

        Returns:
            包含 url, headers, title 的字典

        Raises:
            VideoFetchError: 获取视频信息失败
        """
        try:
            share_url = f"https://www.douyin.com/video/{video_id}"
            video_info = await self.parse_share_url(share_url)

            return {
                "url": video_info.video_url,
                "headers": self.ios_headers,
                "title": video_info.title,
            }
        except VideoFetchError:
            raise
        except Exception as e:
            logger.opt(exception=True).error(f"解析抖音视频失败: {e}")
            raise VideoFetchError(f"获取视频信息失败: {e!s}") from e

    async def parse_video(self, url: str) -> ParseResult:
        async with AsyncClient(timeout=config.HTTP_TIMEOUT) as client:
            response = await client.get(url, headers=self.ios_headers)
            response.raise_for_status()
            text = response.text

        data: dict[str, Any] = self._format_response(text)
        return await self._parse_item(data)

    async def _parse_item(self, data: dict[str, Any]) -> ParseResult:
        """将作品数据转换为统一结果结构"""
        # 检查是否为图文内容
        images = data.get("images")
        if images:
            pic_urls = [img["url_list"][0] for img in images if img.get("url_list")]
            return ParseResult(
                title=data["desc"],
                cover_url=data["video"]["cover"]["url_list"][0]
                if data.get("video", {}).get("cover", {}).get("url_list")
                else "",
                pic_urls=pic_urls,
                author=data["author"]["nickname"],
            )

        video = data["video"]
        video_url, video_size = pick_video_variant(video, config.MAX_VIDEO_SIZE)
        if not video_url:
            # 没有可用的码率档（网页兜底解析不带 bit_rate，或各档都超限），用默认播放地址
            video_url = video["play_addr"]["url_list"][0].replace("playwm", "play")
            if video_url:
                video_url = await get_redirect_url(video_url)
            video_size = video_size or int(video["play_addr"].get("data_size") or 0)

        return ParseResult(
            title=data["desc"],
            cover_url=video["cover"]["url_list"][0],
            video_url=video_url,
            author=data["author"]["nickname"],
            duration_ms=video.get("duration", 0) or 0,
            video_size=video_size,
        )

    def _format_response(self, text: str) -> dict[str, Any]:
        pattern = re.compile(
            pattern=r"window\._ROUTER_DATA\s*=\s*(.*?)</script>",
            flags=re.DOTALL,
        )
        if not (find_res := pattern.search(text)) or not find_res[1]:
            raise ValueError("无法从页面提取视频信息")

        json_data = json.loads(find_res[1].strip())

        video_id_page_key = "video_(id)/page"
        note_id_page_key = "note_(id)/page"

        if video_id_page_key in json_data["loaderData"]:
            original_video_info = json_data["loaderData"][video_id_page_key]["videoInfoRes"]
        elif note_id_page_key in json_data["loaderData"]:
            original_video_info = json_data["loaderData"][note_id_page_key]["videoInfoRes"]
        else:
            raise ValueError("无法解析视频信息")

        if len(original_video_info["item_list"]) == 0:
            err_msg = "无法获取视频信息"
            if len(filter_list := original_video_info["filter_list"]) > 0:
                err_msg = filter_list[0]["detail_msg"] or filter_list[0]["filter_reason"]
            raise ValueError(err_msg)

        return original_video_info["item_list"][0]

    async def parse_share_url(self, share_url: str) -> ParseResult:
        if matched := re.match(r"(video|note)/([0-9]+)", share_url):
            _type, video_id = matched[1], matched[2]
            iesdouyin_url = self._build_iesdouyin_url(_type, video_id)
        else:
            iesdouyin_url = await get_redirect_url(share_url)
            if not (matched := re.search(r"(slides|video|note)/(\d+)", iesdouyin_url)):
                raise ParseError(f"无法从 {share_url} 中解析出 ID")
            _type, video_id = matched[1], matched[2]
            if _type == "slides":
                return await self.parse_slides(video_id)

        # 抖音页面已不再内嵌作品数据，优先使用 Web API
        try:
            data = await fetch_aweme_detail(video_id)
            return await self._parse_item(data)
        except Exception as e:
            logger.warning(f"Web API 解析失败 {video_id}: {e}")

        for url in [
            self._build_m_douyin_url(_type, video_id),
            share_url,
            iesdouyin_url,
        ]:
            try:
                return await self.parse_video(url)
            except Exception as e:
                logger.opt(exception=True).warning(f"解析失败 {url[:60]}, error: {e}")
                continue
        raise VideoFetchError("作品已删除，或资源直链获取失败, 请稍后再试")

    async def parse_slides(self, video_id: str) -> ParseResult:
        """解析多视频链接（如：视频合集、直播回放等）"""
        try:
            try:
                data = await fetch_aweme_detail(video_id)
                return await self._parse_item(data)
            except Exception as e:
                logger.warning(f"Web API 解析 slides 失败 {video_id}: {e}")

            url = self._build_m_douyin_url("video", video_id)
            async with AsyncClient(timeout=config.HTTP_TIMEOUT) as client:
                response = await client.get(url, headers=self.ios_headers)
                response.raise_for_status()
                text = response.text

            data = self._format_response(text)
            return await self._parse_item(data)
        except Exception as e:
            logger.opt(exception=True).error(f"解析抖音视频失败: {e}")
            raise VideoFetchError(f"解析抖音视频失败: {e!s}") from e


async def get_redirect_url(url: str) -> str:
    """获取重定向后的URL"""
    async with AsyncClient(timeout=config.HTTP_TIMEOUT) as client:
        response = await client.get(url, headers=IOS_HEADER, follow_redirects=True)
        return str(response.url)


async def extract_video_info(text: str) -> tuple[str, str]:
    """从文本中提取内容类型和ID

    Returns:
        (content_type, video_id) 元组，content_type 为 "video" / "note" / "slides"，
        未找到返回 ("", "")
    """
    if matched := PATTERNS["douyin"].search(text):
        share_url = matched[0]

        # 如果是短链接，先获取重定向后的URL
        if "v.douyin.com" in share_url:
            share_url = await get_redirect_url(share_url)

        # 从URL中提取内容类型和ID。
        # slides（图文集）也要认：落地页是 /share/slides/<id>/，下游 parse_share_url 同样支持，
        # 这里漏掉的话图文作品在第一道门就被拦掉了。
        if content_match := re.search(r"(slides|video|note)/(\d+)", share_url):
            return (content_match[1], content_match[2])

    return ("", "")


# 创建解析器实例
douyin_parser = DouyinParser()


async def get_video_info(content_type: str, video_id: str) -> ParseResult:
    """获取抖音视频信息

    Args:
        content_type: 内容类型 ("video" 或 "note")
        video_id: 视频 ID

    Returns:
        ParseResult 包含视频或图文信息

    Raises:
        VideoFetchError: 获取视频信息失败
    """
    logger.info(f"尝试获取抖音视频信息: {content_type}/{video_id}")
    try:
        share_url = f"https://www.douyin.com/{content_type}/{video_id}"
        video_info = await douyin_parser.parse_share_url(share_url)
        logger.info(
            f"获取到视频信息: video_url={video_info.video_url}, "
            f"duration_ms={video_info.duration_ms}, video_size={video_info.video_size}, "
            f"pic_urls={video_info.pic_urls}"
        )

        return video_info
    except VideoFetchError:
        raise
    except Exception as e:
        logger.opt(exception=True).error(f"解析抖音视频失败: {e}")
        raise VideoFetchError(f"获取视频信息失败: {e!s}") from e
