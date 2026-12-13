"""共享 SQLite 存储层。"""

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor


async def test_db_works_while_default_executor_is_saturated() -> None:
    """默认线程池被别处的慢调用占满时，数据库照常可用。

    每条消息都要写一次 openid 名录；数据库要是和 ``asyncio.to_thread`` 共用默认线程池，
    一个挂住的同步网络请求就能让所有消息卡在写库上。
    """
    from src.storage import get_db

    loop = asyncio.get_running_loop()
    loop.set_default_executor(ThreadPoolExecutor(max_workers=1))

    started = threading.Event()
    release = threading.Event()

    def hang() -> None:
        started.set()
        release.wait(timeout=10)

    blocker = loop.run_in_executor(None, hang)
    queued = loop.run_in_executor(None, lambda: None)
    try:
        while not started.is_set():
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        assert not queued.done(), "默认线程池应该已经被占满"

        row = await asyncio.wait_for(get_db().fetch_one("SELECT 1 AS value"), timeout=2)
        assert row is not None
        assert row["value"] == 1
    finally:
        release.set()
        await asyncio.gather(blocker, queued)
