"""换模型任务（K4）：embed_backfill_batch、verify_space_migration、purge_space_vectors、
reconcile_space_migrations。

任务名取自 app.knowledge.task_names，用 app.core.worker_runtime.register_task 注册；函数体只把参数
转成类型，交给 run_knowledge_task 在 worker 的常驻事件循环里执行（backfill、verify、maintenance）。
beat 每分钟调一次 reconcile_space_migrations（第 9.3 节）。
"""

from __future__ import annotations

import logging
import uuid

from sqlalchemy.exc import OperationalError

from app.core.worker_runtime import register_task
from app.knowledge import task_names
from app.knowledge.runtime import run_knowledge_task
from app.knowledge.spaces import backfill, maintenance, verify

__all__ = [
    "embed_backfill_batch",
    "purge_space_vectors",
    "reconcile_space_migrations",
    "verify_space_migration",
]

logger = logging.getLogger(__name__)

INVALID_ARGUMENT = "invalid"


def _parse_id(raw: object) -> uuid.UUID | None:
    """参数不是合法 id 时记日志、放弃：重试也不会变好。"""
    try:
        return uuid.UUID(str(raw))
    except ValueError:
        logger.warning("换模型任务的参数不是合法的 id: %r", raw)
        return None


@register_task(task_names.EMBED_BACKFILL_BATCH)
def embed_backfill_batch(migration_id: str) -> str:
    parsed = _parse_id(migration_id)
    if parsed is None:
        return INVALID_ARGUMENT
    outcome = run_knowledge_task(lambda ctx: backfill.run_backfill_batch(ctx, parsed))
    return outcome.value


@register_task(task_names.VERIFY_SPACE_MIGRATION)
def verify_space_migration(migration_id: str) -> str:
    parsed = _parse_id(migration_id)
    if parsed is None:
        return INVALID_ARGUMENT
    outcome = run_knowledge_task(lambda ctx: verify.run_verify(ctx, parsed))
    return outcome.value


# 清理和文档删除的级联删除会争同一批向量行，偶尔死锁或等锁超时：按 BaseTask 的退避自动重试
@register_task(task_names.PURGE_SPACE_VECTORS, autoretry_for=(OperationalError,))
def purge_space_vectors(kb_id: str, space_id: int) -> int:
    parsed = _parse_id(kb_id)
    if parsed is None:
        return 0
    space = int(space_id)
    return run_knowledge_task(lambda ctx: maintenance.purge_space_vectors(ctx, parsed, space))


@register_task(task_names.RECONCILE_SPACE_MIGRATIONS)
def reconcile_space_migrations() -> dict[str, int]:
    report = run_knowledge_task(maintenance.reconcile_space_migrations)
    return {
        "redispatched": report.redispatched,
        "retired": report.retired,
        "purges_resent": report.purges_resent,
    }
