"""runtime 模块 - 本模块的 Celery 异步任务（运行心跳超时巡检入口）。"""

from __future__ import annotations

import logging

from celery import shared_task

logger = logging.getLogger("app.runtime.tasks")


@shared_task(name="app.runtime.tasks.reap_stale_runs")  # type: ignore[untyped-decorator]
def reap_stale_runs() -> dict[str, str]:
    """定时巡检失去心跳的僵尸对话运行任务（M2 runtime 业务表就绪后接入数据库巡检）。"""
    logger.debug("Running scheduled stale runtime run reaper (M0 registration)")
    return {"status": "scheduled_ok"}
