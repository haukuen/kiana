import re

from httpx import AsyncClient
from nonebot import get_plugin_config, logger

from .config import Config
from .exceptions import APIError, VideoSizeExceededError

config = get_plugin_config(Config)


async def get_redirect_url(url: str, headers: dict) -> str:
    """获取重定向后的URL"""
    async with AsyncClient(follow_redirects=True, timeout=config.HTTP_TIMEOUT) as client:
        response = await client.get(url, headers=headers)
        return str(response.url)


# BV 号编解码常量（新版算法 2024+）
_BV_TABLE = "FcwAPNKTMug3GV5Lj7EJnHpWsx4tb8haYeviqBz6rkCy12mUSDQX9RdoZf"
_BV_TR = {_BV_TABLE[i]: i for i in range(58)}
_BV_S = [0, 1, 2, 9, 7, 5, 6, 4, 8, 3, 10, 11]  # 12位全编码映射
_BV_XOR = 23442827791579
_BV_MASK = 2251799813685247  # (1 << 51) - 1
_BV_MAX = 2251799813685248  # 1 << 51

# BV/AV 号正则模式（从 _BV_TABLE 派生，确保一致性）
_BASE58_CHARS = rf"[{_BV_TABLE}]"
_BV_PATTERN_STR = rf"[Bb][Vv]{_BASE58_CHARS}{{10}}"
_AV_PATTERN_STR = r"[Aa][Vv](\d+)"

# 编译的正则对象（用于内部搜索）
_BV_REGEX = re.compile(_BV_PATTERN_STR)
_AV_REGEX = re.compile(_AV_PATTERN_STR)


def is_valid_bvid(bvid: str) -> bool:
    """验证 BV 号是否合法（新版算法）

    使用 2024 年新版 BV-AV 互转算法验证 BV 号的有效性。
    新版算法取消了固定位限制，使用 12 位全编码。

    Args:
        bvid: BV 号字符串（例如：BV17hCTBxE6L）

    Returns:
        bool: True 表示合法的 BV 号，False 表示非法

    Examples:
        >>> is_valid_bvid("BV17hCTBxE6L")  # 新版格式
        True
        >>> is_valid_bvid("BVinvalidbvid")  # 非法字符
        False
    """
    # 1. 长度检查
    if len(bvid) != 12:
        return False

    # 2. 前缀检查
    if not bvid.startswith("BV"):
        return False

    # 3. 字符集检查（所有字符必须在新版 Base58 表中）
    for char in bvid[2:]:  # 跳过 "BV" 前缀
        if char not in _BV_TR:
            return False

    # 4. 解码验证（尝试转换为 AV 号）
    try:
        r = 0
        for i in range(3, 12):
            r = r * 58 + _BV_TR[bvid[_BV_S[i]]]

        aid = (r & _BV_MASK) ^ _BV_XOR

        # AV 号必须是正整数
        return aid > 0
    except (KeyError, ValueError):
        return False


def normalize_video_id(text: str) -> str:
    """标准化视频ID的大小写

    将文本中的 BV/AV 号统一为标准格式：
    - BV号：前缀大写 BV + 10位 Base58 字符（保持原样）
    - AV号：前缀小写 av + 数字

    注意：Base58 字符本身严格区分大小写，不应修改。
    例如：'c' 和 'C' 在 Base58 编码中是不同的字符。

    Args:
        text: 包含视频ID的文本

    Returns:
        标准化后的文本

    Examples:
        >>> normalize_video_id("bv17hCTBxE6L")
        "BV17hCTBxE6L"
        >>> normalize_video_id("AV170001")
        "av170001"
        >>> normalize_video_id("Bv17hCTBxE6L")
        "BV17hCTBxE6L"
    """
    # 标准化 BV 号前缀为大写（保持 Base58 字符原样）
    text = re.sub(rf"\b({_BV_PATTERN_STR})\b", lambda m: "BV" + m[1][2:], text)
    # 标准化 AV 号前缀为小写
    return re.sub(rf"\b{_AV_PATTERN_STR}\b", lambda m: "av" + m[1], text)


# 匹配模式（基于 BV 号算法结构优化，复用核心模式）
PATTERNS = {
    # BV 号格式（新版）: BV + 10个Base58字符（无固定位限制）
    "BV": re.compile(rf"\b({_BV_PATTERN_STR})(?:\s)?(\d{{1,3}})?\b"),
    "av": re.compile(
        rf"\b{_AV_PATTERN_STR}(?:\s)?(\d{{1,3}})?\b"
    ),  # 添加单词边界，防止误匹配avatar等单词
    "b23": re.compile(r"https?://b23\.tv/[A-Za-z\d\._?%&+\-=/#]+"),
    "bili2233": re.compile(r"https?://bili2233\.cn/[A-Za-z\d\._?%&+\-=/#]+"),
    # Bilibili URL 精确匹配（复用 BV/AV 模式）
    "bilibili": re.compile(
        rf"https?://(?:(?:www|m)\.)?bilibili\.com/video/"
        rf"(?:{_BV_PATTERN_STR}|{_AV_PATTERN_STR})"
        rf"(?:[/?#].*)?"
    ),
}


async def _extract_from_url(matched: re.Match, key: str) -> tuple[str, str]:
    """从URL中提取视频ID"""
    match key:
        case "b23" | "bili2233":
            url = await get_redirect_url(matched[0], headers=config.API_HEADERS)
            return await extract_video_id(url)
        case "BV":
            # 规范化前缀为大写 BV（正则匹配时不区分大小写）
            bvid = normalize_video_id(matched[1])
            if is_valid_bvid(bvid):
                return "bvid", bvid
            logger.debug(f"无效的 BV 号: {bvid}")
            return "", ""
        case "av":
            return "avid", matched[1]
        case "bilibili":
            # 使用精确的 BV 号格式（Base58 + 固定位）
            if bv_match := _BV_REGEX.search(matched[0]):
                # 规范化前缀为大写 BV
                bvid = normalize_video_id(bv_match[0])
                if is_valid_bvid(bvid):
                    return "bvid", bvid
                logger.debug(f"无效的 BV 号: {bvid}")
            if av_match := _AV_REGEX.search(matched[0]):
                return "avid", av_match[1]
    return "", ""


async def extract_video_id(text: str) -> tuple[str, str]:
    """从文本中提取视频ID"""
    for key, pattern in PATTERNS.items():
        if matched := pattern.search(text):
            result = await _extract_from_url(matched, key)
            if result != ("", ""):
                return result

    return "", ""


async def get_video_info(bvid: str | None = None, avid: int | None = None) -> dict:
    """获取 Bilibili 视频详细信息

    Args:
        bvid: BV 号
        avid: AV 号

    Returns:
        视频信息字典

    Raises:
        APIError: 参数缺失或 API 返回错误
    """
    if not bvid and not avid:
        raise APIError("必须提供 bvid 或 avid 参数！")

    params = {"bvid": bvid, "aid": avid}

    async with AsyncClient(follow_redirects=True, timeout=config.HTTP_TIMEOUT) as client:
        response = await client.get(
            config.BILIBILI_VIEW_API_URL, headers=config.API_HEADERS, params=params
        )
        response.raise_for_status()
        data = response.json()

        if data.get("code") != 0:
            raise APIError(
                f"获取视频信息失败：{data.get('message', '未知错误')}",
                code=data.get("code"),
            )

        return data["data"]


async def get_video_stream(bvid: str | None = None, avid: int | None = None) -> dict:
    """获取 Bilibili 视频流信息

    Args:
        bvid: BV 号
        avid: AV 号

    Returns:
        包含 url 和 headers 的字典

    Raises:
        APIError: API 返回错误或缺失 cid
        VideoSizeExceededError: 视频大小超限
    """
    video_info = await get_video_info(bvid=bvid, avid=avid)

    cid = video_info.get("cid")
    if not cid:
        raise APIError("未能获取视频的 cid！")

    params = {
        "cid": cid,
        "qn": config.VIDEO_QUALITY,
    }
    if bvid:
        params["bvid"] = bvid
    elif avid:
        params["avid"] = avid

    async with AsyncClient(follow_redirects=True, timeout=config.HTTP_TIMEOUT) as client:
        response = await client.get(
            config.BILIBILI_API_URL, headers=config.API_HEADERS, params=params
        )
        response.raise_for_status()
        data = response.json()

        if data.get("code") != 0:
            raise APIError(
                f"获取视频信息失败：{data.get('message', '未知错误')}",
                code=data.get("code"),
            )

        video_url = data["data"]["durl"][0]["url"]
        video_size = int(data["data"]["durl"][0]["size"])
        max_size_mb = config.MAX_VIDEO_SIZE / 1024 / 1024

        if video_size > config.MAX_VIDEO_SIZE:
            raise VideoSizeExceededError(video_size / 1024 / 1024, max_size_mb)

        return {"url": video_url, "headers": config.API_HEADERS}
