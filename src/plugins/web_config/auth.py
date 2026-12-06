"""管理页访问鉴权。

- 配置了 ``web_config_token``：请求必须带 ``Authorization: Bearer <token>``。
- 没配置：只允许监听在回环地址时使用（``HOST=127.0.0.1``）。监听 ``0.0.0.0`` 等
  对外地址时一律拒绝。

不按请求来源 IP 判断「本机」：Docker 端口映射进来的请求源 IP 是网关，同机反向代理转发的
请求源 IP 又总是 127.0.0.1，按来源判断要么谁都进不去，要么谁都能进。
"""

import ipaddress
import secrets

from fastapi import Header, HTTPException
from nonebot import get_driver


def listening_on_loopback() -> bool:
    host = str(get_driver().config.host)
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def auth_mode() -> str:
    """``token`` / ``loopback`` / ``disabled``，前端据此决定是否显示登录框。"""
    from . import plugin_config  # noqa: PLC0415

    if plugin_config().web_config_token:
        return "token"
    return "loopback" if listening_on_loopback() else "disabled"


def verify_token(authorization: str | None = Header(default=None)) -> None:
    """FastAPI 依赖：校验访问权限。"""
    from . import plugin_config  # noqa: PLC0415

    token = plugin_config().web_config_token
    if not token:
        if listening_on_loopback():
            return
        raise HTTPException(403, "管理页已禁用：监听在非回环地址时必须配置 web_config_token")

    provided = (authorization or "").removeprefix("Bearer ").strip()
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "需要登录")
    if not secrets.compare_digest(provided.encode(), token.encode()):
        raise HTTPException(401, "口令错误")


__all__ = ["auth_mode", "listening_on_loopback", "verify_token"]
