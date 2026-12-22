from typing import Literal

from pydantic import BaseModel, Field


class Config(BaseModel):
    # 平台解析开关
    enable_bilibili: bool = Field(default=True, description="是否解析 B 站链接")
    enable_douyin: bool = Field(default=True, description="是否解析抖音链接")
    enable_xiaohongshu: bool = Field(default=True, description="是否解析小红书链接")
    enable_heybox: bool = Field(default=True, description="是否解析小黑盒链接")
    xiaohongshu_cookie: str = Field(
        default="", description="小红书 Cookie", json_schema_extra={"secret": True}
    )

    # Bilibili 分群配置
    bilibili_group_mode: Literal["all", "whitelist", "blacklist"] = Field(
        default="all", description="B 站解析的群组控制模式"
    )
    bilibili_group_whitelist: list[str] = Field(
        default=[], description="B 站解析白名单群(仅在 whitelist 模式生效)"
    )
    bilibili_group_blacklist: list[str] = Field(
        default=[], description="B 站解析黑名单群(仅在 blacklist 模式生效)"
    )

    # Douyin 分群配置
    douyin_group_mode: Literal["all", "whitelist", "blacklist"] = Field(
        default="all", description="抖音解析的群组控制模式"
    )
    douyin_group_whitelist: list[str] = Field(
        default=[], description="抖音解析白名单群(仅在 whitelist 模式生效)"
    )
    douyin_group_blacklist: list[str] = Field(
        default=[], description="抖音解析黑名单群(仅在 blacklist 模式生效)"
    )

    # Xiaohongshu 分群配置
    xiaohongshu_group_mode: Literal["all", "whitelist", "blacklist"] = Field(
        default="all", description="小红书解析的群组控制模式"
    )
    xiaohongshu_group_whitelist: list[str] = Field(
        default=[], description="小红书解析白名单群(仅在 whitelist 模式生效)"
    )
    xiaohongshu_group_blacklist: list[str] = Field(
        default=[], description="小红书解析黑名单群(仅在 blacklist 模式生效)"
    )

    # Heybox 分群配置
    heybox_group_mode: Literal["all", "whitelist", "blacklist"] = Field(
        default="all", description="小黑盒解析的群组控制模式"
    )
    heybox_group_whitelist: list[str] = Field(
        default=[], description="小黑盒解析白名单群(仅在 whitelist 模式生效)"
    )
    heybox_group_blacklist: list[str] = Field(
        default=[], description="小黑盒解析黑名单群(仅在 blacklist 模式生效)"
    )

    BILIBILI_API_URL: str = "https://api.bilibili.com/x/player/playurl"
    BILIBILI_VIEW_API_URL: str = "https://api.bilibili.com/x/web-interface/view"

    USER_AGENT: str = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36"
    REFERER: str = "https://www.bilibili.com/"

    API_HEADERS: dict = {
        "User-Agent": USER_AGENT,
        "Referer": REFERER,
    }

    # 视频相关参数
    VIDEO_QUALITY: int = Field(default=64, description="B 站视频清晰度参数（qn）")

    # 视频限制
    # QQ 官方视频软限制 30MB，超过会降级成文件发送；文档没说 MB 按 1000 还是 1024 算，留出余量
    MAX_VIDEO_SIZE: int = Field(
        default=28 * 1024 * 1024,
        description="最大视频大小（字节），QQ 视频超过 30MB 会变成文件发送",
    )
    MAX_VIDEO_DURATION: int = Field(default=300, description="最大视频时长（秒）")

    # HTTP 超时配置
    HTTP_TIMEOUT: float = Field(default=30.0, description="常规 HTTP 请求超时（秒）")
    DOWNLOAD_TIMEOUT: float = Field(default=60.0, description="下载请求超时（秒）")
