"""toolhub 模块 - 本模块的 Celery 异步任务（仓库吊销列表定时轮询入口）。"""

from __future__ import annotations

import logging

from celery import shared_task

logger = logging.getLogger("app.toolhub.tasks")


@shared_task(name="app.toolhub.tasks.poll_store_revocations")  # type: ignore[untyped-decorator]
def poll_store_revocations() -> dict[str, str]:
    """每 10 分钟向仓库轮询已吊销包清单并自动停用受影响工具（M3/M4 接入仓库索引同步）。"""
    logger.debug("Running scheduled store revocation poll (M0 registration)")
    return {"status": "scheduled_ok"}
