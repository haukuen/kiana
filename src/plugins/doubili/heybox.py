"""小黑盒帖子解析

分享卡片到机器人是一个 text 段，链接形如::

    https://api.xiaoheihe.cn/v3/bbs/app/api/web/share?...&link_id=b9f4730b14b2&...

解析只有一条路：带签名调 ``api.xiaoheihe.cn/bbs/app/link/tree``。实测（2026-12）分享链接 302
跳到的是纯 SPA 空壳，Location 里没有 redirect_data，页面里也没有 ``__NUXT_DATA__`` /
``__INITIAL_STATE__``，所以网页兜底拿不到内容；``share/data/`` 要登录，``feeds/single`` 404。

签名算法照搬 Mzkena99/nonebot_plugin_heybox_parser（MIT）。
"""

import hashlib
import html
import json
import re
import secrets
import time
from dataclasses import dataclass, field

from httpx import AsyncClient
from nonebot import get_plugin_config

from .config import Config
from .exceptions import APIError, ParseError

config = get_plugin_config(Config)

# 小黑盒 API 动态签名用的字符表
HKEY_ALPHABET = "AB45STUVWZEFGJ6CH01D237IXYPQRKLMN89"

TREE_PATH = "/bbs/app/link/tree"
TREE_URL = "https://api.xiaoheihe.cn/bbs/app/link/tree"

# 匹配分享链接。卡片里的 jump_url 和 App「复制链接」都是这个形式
PATTERNS = {
    "heybox": re.compile(
        r"https?://(?:[\w-]+\.)*xiaoheihe\.cn/[^\s\"'\\]*?[?&]link_id=[0-9A-Za-z]+[^\s\"'\\]*"
    ),
    "heybox_link": re.compile(r"https?://(?:www\.)?xiaoheihe\.cn/app/bbs/link/[0-9A-Za-z]+"),
}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.xiaoheihe.cn/",
    "Origin": "https://www.xiaoheihe.cn",
}

# 接口公共参数。不登录也能拿到完整帖子，heybox_id / device_id 留空即可
COMMON_PARAMS = {
    "os_type": "web",
    "app": "heybox",
    "client_type": "web",
    "version": "999.0.4",
    "web_version": "2.5",
    "x_client_type": "web",
    "x_app": "heybox_website",
    "heybox_id": "",
    "x_os_type": "Windows",
    "device_info": "Chrome",
    "device_id": "",
    "owner_only": "1",
}

# <p>/<br>/<div> 等块级标签换成换行，其余标签直接去掉
_BLOCK_TAG = re.compile(r"</?(?:p|div|br|h[1-6]|li)\b[^>]*>", re.IGNORECASE)
_A_TAG = re.compile(r"<a\b[^>]*>(.*?)</a>", re.DOTALL | re.IGNORECASE)
_TAG = re.compile(r"<[^>]+>")
# 表情码，如 [cube_流口水]
_EMOTICON = re.compile(r"\[cube_[^\]]*\]")


@dataclass
class PostResult:
    """小黑盒帖子"""

    title: str
    author: str = ""
    text: str = ""
    pic_urls: list[str] = field(default_factory=list)
    video_url: str = ""
    video_duration: int = 0
    video_width: int = 0
    video_height: int = 0
    link_id: str = ""


# ---------- 签名 ----------


def _hkey_mix(v: int) -> int:
    return ((v << 1) ^ 27) & 255 if v & 128 else v << 1


def _hkey_qm(v: int) -> int:
    return _hkey_mix(v) ^ v


def _hkey_dollar(v: int) -> int:
    return _hkey_qm(_hkey_mix(v))


def _hkey_ym(v: int) -> int:
    return _hkey_dollar(_hkey_qm(_hkey_mix(v)))


def _hkey_gm(v: int) -> int:
    return _hkey_ym(v) ^ _hkey_dollar(v) ^ _hkey_qm(v)


def _hkey_km(values: list[int]) -> list[int]:
    if len(values) < 4:
        values = values + [0] * (4 - len(values))
    mixed = [
        _hkey_gm(values[0]) ^ _hkey_ym(values[1]) ^ _hkey_dollar(values[2]) ^ _hkey_qm(values[3]),
        _hkey_qm(values[0]) ^ _hkey_gm(values[1]) ^ _hkey_ym(values[2]) ^ _hkey_dollar(values[3]),
        _hkey_dollar(values[0]) ^ _hkey_qm(values[1]) ^ _hkey_gm(values[2]) ^ _hkey_ym(values[3]),
        _hkey_ym(values[0]) ^ _hkey_dollar(values[1]) ^ _hkey_qm(values[2]) ^ _hkey_gm(values[3]),
    ]
    return mixed + values[4:]


def _hkey_av(value: str, end_offset: int) -> str:
    alphabet = HKEY_ALPHABET[:end_offset]
    return "".join(alphabet[ord(char) % len(alphabet)] for char in value)


def _hkey_sv(value: str) -> str:
    return "".join(HKEY_ALPHABET[ord(char) % len(HKEY_ALPHABET)] for char in value)


def _interleave(values: list[str]) -> str:
    output = []
    for index in range(max(len(v) for v in values)):
        for v in values:
            if index < len(v):
                output.append(v[index])
    return "".join(output)


def _hkey_ov(path: str, timestamp: int, nonce: str) -> str:
    normalized_path = "/" + "/".join(part for part in path.split("/") if part) + "/"
    seed = _interleave([_hkey_av(str(timestamp), -2), _hkey_sv(normalized_path), _hkey_sv(nonce)])[
        :20
    ]
    digest = hashlib.md5(seed.encode(), usedforsecurity=False).hexdigest()
    check = str(sum(_hkey_km([ord(char) for char in digest[-6:]])) % 100).zfill(2)
    prefix = _hkey_av(digest[:5], -4)
    return f"{prefix}{check}"


def get_web_signature(path: str) -> dict[str, str]:
    """生成小黑盒 Web API 的签名参数

    Args:
        path: 接口路径，如 ``/bbs/app/link/tree``

    Returns:
        含 hkey、_time、nonce 的字典，拼到 query 里
    """
    timestamp = int(time.time())
    seed = f"{timestamp}{secrets.token_hex(16)}".encode()
    nonce = hashlib.md5(seed, usedforsecurity=False).hexdigest().upper()
    return {
        "hkey": _hkey_ov(path, timestamp + 1, nonce),
        "_time": str(timestamp),
        "nonce": nonce,
    }


# ---------- 链接与正文 ----------


def extract_link_id(text: str) -> str:
    """从消息文本里提取 link_id

    卡片文本里 URL 可能带 ``&amp;``，先 unescape 再匹配。

    Args:
        text: 消息纯文本

    Returns:
        link_id，没有则返回空串
    """
    if not text:
        return ""
    text = html.unescape(text).replace("\\/", "/")
    matched = PATTERNS["heybox"].search(text)
    if matched:
        id_match = re.search(r"[?&]link_id=([0-9A-Za-z]+)", matched[0])
        if id_match:
            return id_match[1]
    matched = PATTERNS["heybox_link"].search(text)
    if matched:
        return matched[0].rsplit("/", 1)[1]
    return ""


def clean_image_url(url: str) -> str:
    """去掉图片链接里的 CDN 缩略图后缀和七牛处理参数

    ``…/xxx/thumb.png`` 是 JPEG 缩略图（约 145KB），去掉 ``/thumb.png`` 就是 PNG 原图
    （约 1.1MB）。``?imageMogr2/…`` 是七牛裁剪参数，去掉后 GIF 才会保留动画。

    Args:
        url: 原始图片链接

    Returns:
        原图链接
    """
    if not url:
        return ""
    return url.split("?", 1)[0].removesuffix("/thumb.png")


def _strip_tags(text: str) -> str:
    """把正文 HTML 转成纯文本：块级标签换行，<a> 只留文字，表情码去掉"""
    value = _BLOCK_TAG.sub("\n", text)
    value = _A_TAG.sub(r"\1", value)
    value = _TAG.sub("", value)
    value = html.unescape(value)
    value = _EMOTICON.sub("", value)
    value = re.sub(r"[ \t\u3000]+", " ", value)
    return re.sub(r"\n{3,}", "\n\n", value).strip()


def _parse_blocks(text: str) -> tuple[str, list[str]]:
    """解析 ``link.text``：JSON 字符串 → 块数组

    图文帖的块有两种：``html`` 块是正文段落（内含 ``<img>`` 占位），``img`` 块是图片本身
    （带 url / width / height）。每张图在两处都会出现，域名还不同（imgheybox 与
    imgheybox1），所以只从 ``img`` 块取图，``html`` 块只用来取文字。

    视频帖的 text 就是纯文本，不是 JSON。

    Args:
        text: ``link["text"]`` 原始值

    Returns:
        (正文纯文本, 图片链接列表)
    """
    if not text:
        return "", []
    try:
        blocks = json.loads(text)
    except json.JSONDecodeError:
        return _strip_tags(text), []
    if not isinstance(blocks, list):
        return _strip_tags(text), []

    html_parts: list[str] = []
    images: list[str] = []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        block_type = block.get("type")
        if block_type == "html" and isinstance(block.get("text"), str):
            html_parts.append(block["text"])
        elif block_type == "img":
            # <img> 占位对应一个空段落，正文里会多出空行，_strip_tags 会压掉
            url = clean_image_url(block.get("url") or block.get("origin_url") or "")
            if url and url not in images:
                images.append(url)
    return _strip_tags("".join(html_parts)), images


# ---------- 接口 ----------


async def fetch_link_tree(link_id: str) -> dict:
    """调 link/tree 接口

    Args:
        link_id: 帖子 link_id

    Returns:
        ``result`` 字典

    Raises:
        APIError: 接口返回非 ok，或触发风控
        ParseError: 响应不是 JSON
    """
    params = {**COMMON_PARAMS, "link_id": link_id, **get_web_signature(TREE_PATH)}
    async with AsyncClient(timeout=config.HTTP_TIMEOUT, headers=HEADERS) as client:
        response = await client.get(TREE_URL, params=params)
    if response.status_code != 200:
        raise APIError(f"link/tree HTTP {response.status_code}")
    try:
        data = response.json()
    except ValueError as e:
        raise ParseError(f"link/tree 响应不是 JSON: {e}") from e
    if not isinstance(data, dict):
        raise ParseError("link/tree 响应不是对象")
    status = data.get("status")
    if status == "show_captcha":
        # 触发腾讯验证码风控。机器人过不了，别重试
        raise APIError("触发小黑盒验证码风控")
    if status == "failed":
        raise APIError(f"获取帖子失败: {data.get('msg') or status}")
    if status != "ok":
        raise APIError(f"link/tree 状态异常: {status}")
    result = data.get("result")
    if not isinstance(result, dict) or not isinstance(result.get("link"), dict):
        raise ParseError("link/tree 缺少 link 数据")
    return result


async def parse_post(link_id: str) -> PostResult:
    """解析小黑盒帖子

    Args:
        link_id: 帖子 link_id

    Returns:
        帖子内容

    Raises:
        APIError: 接口错误或风控
        ParseError: 数据结构异常
    """
    result = await fetch_link_tree(link_id)
    link = result["link"]
    user = link.get("user") or {}
    if not isinstance(user, dict):
        user = {}
    text, images = _parse_blocks(link.get("text") or "")

    if link.get("has_video"):
        # 视频帖字段是平铺在 link 上的，不用去 text 里挖
        return PostResult(
            title=(link.get("title") or "").strip(),
            author=user.get("username", ""),
            text=text,
            pic_urls=[],
            video_url=link.get("video_url") or "",
            video_duration=int(link.get("video_duration") or 0),
            video_width=int(link.get("video_width") or 0),
            video_height=int(link.get("video_height") or 0),
            link_id=link_id,
        )

    return PostResult(
        title=(link.get("title") or "小黑盒帖子").strip(),
        text=text,
        author=user.get("username", ""),
        pic_urls=images,
        link_id=link_id,
    )
