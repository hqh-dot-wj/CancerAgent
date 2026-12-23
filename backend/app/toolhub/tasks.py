"""toolhub 的 Celery 任务（docs/design/toolhub-v1.md 3.4、第 13 节；store-v1.md 6.2）。

- sync_due_tools：beat 每 5 分钟跑一次，同步 next_sync_at 到期的 MCP 服务（admin/sync_runner.py）；
- sync_store：beat 每分钟跑一次，到了 TOOLHUB_STORE_SYNC_MINUTES 才真的同步；后台的「立即同步」
  也投递它（force=True）；
- purge_skill_workspaces：beat 每小时跑一次，删过期的技能会话和它的快照（skills/purging.py，
  store-v1.md 10.1）。
"""

from __future__ import annotations

import logging
from dataclasses import asdict

from app.core.utils import utcnow
from app.core.worker_runtime import register_task, run_in_worker_loop, worker_resources
from app.toolhub.admin.sync_runner import SyncRunnerDeps, run_due_syncs
from app.toolhub.skills.objects import SkillObjects
from app.toolhub.skills.purging import purge_expired_sessions
from app.toolhub.store_client.sync import StoreSyncDeps, run_store_sync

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


@register_task("app.toolhub.tasks.sync_store")
def sync_store(*, force: bool = False) -> dict[str, str]:
    """同步仓库的签名索引、目录和吊销清单，停用被吊销的工具（store-v1.md 6.2、6.5）。"""
    resources = worker_resources()
    deps = StoreSyncDeps(
        settings=resources.settings,
        session_factory=resources.db.session_factory,
        redis=resources.redis,
    )
    outcome = run_in_worker_loop(lambda: run_store_sync(deps, force=force))
    return {"outcome": outcome.value}


@register_task("app.toolhub.tasks.purge_skill_workspaces")
def purge_skill_workspaces() -> dict[str, int]:
    """返回删掉的会话数，和快照没删干净、留到下一次的会话数。"""
    resources = worker_resources()
    factory, objects = resources.db.session_factory, SkillObjects(resources.storage)
    report = run_in_worker_loop(lambda: purge_expired_sessions(factory, objects, now=utcnow()))
    logger.info("技能会话清理：删掉 %d 个，留到下次的 %d 个", report.purged, report.left)
    return asdict(report)
