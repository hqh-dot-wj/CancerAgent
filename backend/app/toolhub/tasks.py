"""toolhub 的 Celery 任务（docs/design/toolhub-v1.md 3.4、第 13 节）。

- sync_due_tools：beat 每 5 分钟跑一次，同步 next_sync_at 到期的 MCP 服务（admin/sync_runner.py）；
- poll_store_revocations：仓库吊销清单的轮询，M4 接入仓库以后实现，现在只占位。
"""

from __future__ import annotations

import logging

from app.core.worker_runtime import register_task, run_in_worker_loop, worker_resources
from app.toolhub.admin.sync_runner import SyncRunnerDeps, run_due_syncs

logger = logging.getLogger("app.toolhub.tasks")


@register_task("app.toolhub.tasks.sync_due_tools")
def sync_due_tools() -> dict[str, int]:
    """取到期的工具逐个同步（3.4）；返回同步成功、失败、跳过的个数，进 Celery 结果便于排查。"""
    resources = worker_resources()
    deps = SyncRunnerDeps(
        settings=resources.settings,
        session_factory=resources.db.session_factory,
        cipher=resources.cipher,
    )
    return run_in_worker_loop(lambda: run_due_syncs(deps))


@register_task("app.toolhub.tasks.poll_store_revocations")
def poll_store_revocations() -> dict[str, str]:
    """每 10 分钟向仓库轮询已吊销包清单并自动停用受影响工具（M4 接入仓库索引同步）。"""
    logger.debug("Running scheduled store revocation poll (M0 registration)")
    return {"status": "scheduled_ok"}
