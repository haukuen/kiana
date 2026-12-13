"""Lightweight SQLite manager for shared bot storage."""

from __future__ import annotations

import asyncio
import os
import sqlite3
from collections.abc import Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any


class SQLiteManager:
    """Serialize SQLite access across async code paths."""

    _instance: SQLiteManager | None = None

    def __init__(self, db_path: Path):
        self._db_path = db_path
        self._db_path.parent.mkdir(parents=True, exist_ok=True)

        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA foreign_keys=ON;")

        self._lock = asyncio.Lock()
        # 独占一个线程，不用事件循环的默认线程池：默认池全进程共用（asyncio.to_thread、
        # DNS 解析都在里面），被别处的慢调用占满时，每条消息都要做的写库会跟着排队，
        # 整个 bot 就卡住了。
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="kiana-sqlite")

    @property
    def path(self) -> Path:
        return self._db_path

    def ensure_schema(self, statements: Iterable[str]) -> None:
        """Run schema creation statements synchronously."""
        with self._conn:
            for statement in statements:
                self._conn.execute(statement)

    def fetch_all_sync(self, sql: str, params: Sequence[Any] | None = None) -> list[sqlite3.Row]:
        """Run a read-only query synchronously.

        Only meant for startup-time schema inspection (e.g. ``PRAGMA table_info``)
        before the event loop is driving :meth:`execute` / :meth:`fetch_all`.
        """
        args = tuple(params) if params is not None else ()
        return self._conn.execute(sql, args).fetchall()

    def execute_schema(self, sql: str) -> None:
        """Run a single schema-altering statement synchronously."""
        with self._conn:
            self._conn.execute(sql)

    async def execute(self, sql: str, params: Sequence[Any] | None = None) -> None:
        await self._run(sql, params, fetch_kind=None)

    async def fetch_one(self, sql: str, params: Sequence[Any] | None = None) -> sqlite3.Row | None:
        return await self._run(sql, params, fetch_kind="one")

    async def fetch_all(self, sql: str, params: Sequence[Any] | None = None) -> list[sqlite3.Row]:
        result = await self._run(sql, params, fetch_kind="all")
        return result if result is not None else []

    async def close(self) -> None:
        async with self._lock:
            self._dispose()

    def _dispose(self) -> None:
        """关闭连接并回收专用线程。"""
        self._conn.close()
        self._executor.shutdown(wait=False)

    async def _run(self, sql: str, params: Sequence[Any] | None, fetch_kind: str | None) -> Any:
        args = tuple(params) if params is not None else ()
        loop = asyncio.get_running_loop()
        async with self._lock:
            return await loop.run_in_executor(
                self._executor, self._execute_sync, sql, args, fetch_kind
            )

    def _execute_sync(self, sql: str, params: tuple[Any, ...], fetch_kind: str | None) -> Any:
        cursor = self._conn.execute(sql, params)
        result: Any
        if fetch_kind == "one":
            result = cursor.fetchone()
        elif fetch_kind == "all":
            result = cursor.fetchall()
        else:
            result = None
        self._conn.commit()
        return result


def _resolve_db_path() -> Path:
    env_db_path = os.getenv("KIANA_DB_PATH")
    if env_db_path:
        return Path(env_db_path).expanduser().resolve()

    project_root = Path(__file__).resolve().parents[2]
    return project_root / "data" / "kiana.sqlite3"


def get_db() -> SQLiteManager:
    """Return the singleton SQLite manager instance."""
    db_path = _resolve_db_path()
    if SQLiteManager._instance is None:
        SQLiteManager._instance = SQLiteManager(db_path)
    elif SQLiteManager._instance.path != db_path:
        SQLiteManager._instance._dispose()
        SQLiteManager._instance = SQLiteManager(db_path)
    return SQLiteManager._instance
