"""openid 名录：记录机器人见过的群和用户，配置白名单时从这里选。

QQ 官方机器人只给 openid，没有查群名、群成员的接口，所以只能在收到消息时顺手记下
（openid、发送者的 username、最近出现时间）。群没有名字，靠管理页上手填的备注区分。

记录是旁路的：写库失败只记日志，不影响任何插件处理消息。
"""

import time
from typing import Any, Literal

from nonebot import logger
from nonebot.adapters import Event
from nonebot.adapters.qq import (
    C2CMessageCreateEvent,
    GroupMessageCreateEvent,
    InteractionCreateEvent,
)
from nonebot.message import event_preprocessor

from src.storage import get_db

Kind = Literal["group", "user"]

_TOUCH_INTERVAL_SECONDS = 60
"""同一个 openid 一分钟内只写一次库，避免群里刷屏时每条消息都写。"""

_last_touch: dict[tuple[str, str], float] = {}


def ensure_schema() -> None:
    get_db().ensure_schema(
        [
            """
            CREATE TABLE IF NOT EXISTS web_config_directory (
                kind TEXT NOT NULL,
                openid TEXT NOT NULL,
                name TEXT,
                note TEXT,
                last_group TEXT,
                first_seen INTEGER NOT NULL,
                last_seen INTEGER NOT NULL,
                PRIMARY KEY (kind, openid)
            )
            """,
        ]
    )


async def touch(kind: Kind, openid: str, name: str | None = None, group: str | None = None) -> None:
    """记录一次出现；name / group 为空时保留旧值。"""
    now = time.time()
    key = (kind, openid)
    if now - _last_touch.get(key, 0) < _TOUCH_INTERVAL_SECONDS:
        return
    _last_touch[key] = now
    await get_db().execute(
        """
        INSERT INTO web_config_directory (kind, openid, name, last_group, first_seen, last_seen)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT (kind, openid) DO UPDATE SET
            name = COALESCE(excluded.name, name),
            last_group = COALESCE(excluded.last_group, last_group),
            last_seen = excluded.last_seen
        """,
        (kind, openid, name or None, group, int(now), int(now)),
    )


async def list_entries() -> dict[str, list[dict[str, Any]]]:
    rows = await get_db().fetch_all(
        "SELECT kind, openid, name, note, last_group, first_seen, last_seen "
        "FROM web_config_directory ORDER BY last_seen DESC"
    )
    result: dict[str, list[dict[str, Any]]] = {"group": [], "user": []}
    for row in rows:
        result.setdefault(row["kind"], []).append(dict(row))
    return result


async def set_note(kind: Kind, openid: str, note: str) -> None:
    """设置备注；名录里还没有这个 openid 时也会创建（方便手动登记）。"""
    now = int(time.time())
    await get_db().execute(
        """
        INSERT INTO web_config_directory (kind, openid, note, first_seen, last_seen)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT (kind, openid) DO UPDATE SET note = excluded.note
        """,
        (kind, openid, note.strip() or None, now, now),
    )


async def delete_entry(kind: Kind, openid: str) -> None:
    _last_touch.pop((kind, openid), None)
    await get_db().execute(
        "DELETE FROM web_config_directory WHERE kind = ? AND openid = ?", (kind, openid)
    )


@event_preprocessor
async def _record_event(event: Event) -> None:
    try:
        if isinstance(event, GroupMessageCreateEvent):
            await touch("group", event.group_openid)
            await touch(
                "user", event.author.member_openid, event.author.username, event.group_openid
            )
        elif isinstance(event, C2CMessageCreateEvent):
            await touch("user", event.author.user_openid, event.author.username)
        elif isinstance(event, InteractionCreateEvent):
            if event.group_openid:
                await touch("group", event.group_openid)
            if user := event.group_member_openid or event.user_openid:
                await touch("user", user, group=event.group_openid)
    except Exception as e:
        logger.warning(f"记录 openid 名录失败: {e}")


__all__ = ["delete_entry", "ensure_schema", "list_entries", "set_note", "touch"]
