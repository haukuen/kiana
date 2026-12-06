"""管理页 REST 接口，前缀 ``/web_config/api``。

除 ``/meta`` 外都要通过 :func:`auth.verify_token`。
"""

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from . import directory, service
from .auth import auth_mode, verify_token

public = APIRouter(prefix="/web_config/api", tags=["web_config"])
router = APIRouter(
    prefix="/web_config/api", tags=["web_config"], dependencies=[Depends(verify_token)]
)


class ConfigPatch(BaseModel):
    set: dict[str, Any] = Field(default_factory=dict, description="要写入覆盖层的配置项")
    unset: list[str] = Field(default_factory=list, description="要从覆盖层删除的配置项")


class NoteBody(BaseModel):
    note: str = Field(default="", max_length=100)


@public.get("/meta")
def get_meta() -> dict[str, Any]:
    """前端启动时调用：是否需要登录。"""
    return {"auth": auth_mode()}


@router.get("/state")
def get_state() -> dict[str, Any]:
    return service.config_state()


@router.patch("/config")
def patch_config(body: ConfigPatch) -> dict[str, Any]:
    if not body.set and not body.unset:
        raise HTTPException(400, "没有要保存的修改")
    try:
        service.apply_changes(body.set, body.unset)
    except service.ConfigError as e:
        raise HTTPException(422, {"problems": e.problems}) from e
    except OSError as e:
        raise HTTPException(500, f"写入覆盖层失败：{e}") from e
    return service.config_state()


@router.get("/directory")
async def get_directory() -> dict[str, list[dict[str, Any]]]:
    return await directory.list_entries()


@router.put("/directory/{kind}/{openid}")
async def put_note(kind: Literal["group", "user"], openid: str, body: NoteBody) -> dict[str, bool]:
    await directory.set_note(kind, openid, body.note)
    return {"ok": True}


@router.delete("/directory/{kind}/{openid}")
async def delete_directory_entry(kind: Literal["group", "user"], openid: str) -> dict[str, bool]:
    await directory.delete_entry(kind, openid)
    return {"ok": True}


__all__ = ["public", "router"]
