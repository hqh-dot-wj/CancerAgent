"""按名投递知识库任务：在提交之后调用，投递失败只记日志，巡检按表状态补投。"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence

from app.core.utils import gather_bounded
from app.knowledge.ports import TaskQueue

__all__ = ["dispatch", "dispatch_each"]

logger = logging.getLogger(__name__)

DISPATCH_CONCURRENCY = 16  # 整库重建时并发投递，broker 慢的时候请求也不至于排很久


async def dispatch(queue: TaskQueue, name: str, target: uuid.UUID) -> None:
    """在提交之后调用。投递失败只记日志：表状态已经提交，巡检会补投。"""
    if not await queue.send(name, (str(target),)):
        logger.warning("任务投递失败，等巡检补投: %s %s", name, target)


async def dispatch_each(queue: TaskQueue, name: str, targets: Sequence[uuid.UUID]) -> None:
    async def _send(target: uuid.UUID) -> bool:
        return await queue.send(name, (str(target),))

    results = await gather_bounded(targets, _send, concurrency=DISPATCH_CONCURRENCY)
    failed = results.count(False)
    if failed:
        logger.warning("%d 个任务投递失败，等巡检补投: %s", failed, name)
