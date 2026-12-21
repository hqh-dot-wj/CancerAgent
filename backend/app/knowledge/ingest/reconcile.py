"""巡检（docs/design/knowledge-v1.md 第 6.5 节）：beat 每 60 秒调用一次 reconcile_ingest。

数据库是事实来源，任务只是提醒：进程在「提交」和「投递」之间崩溃、broker 丢了消息，都靠这里补投。

| 条件 | 动作 |
| processing，租约为空或已过期，updated_at 早于 2 分钟前 | 补投对应阶段的任务 |
| deleting，updated_at 早于 2 分钟前（所属知识库不在删除中） | purge_document |
| uploading，创建超过上传链接有效期再加 1 小时 | 直接删掉文档行和对象 |
| 知识库 deleting，updated_at 早于 2 分钟前 | purge_knowledge_base |

每类每轮最多 200 条。选中的行在同一条语句里刷新 updated_at：队列积压时，同一行 2 分钟内不会被
重复补投；FOR UPDATE SKIP LOCKED 让并发的巡检互不等待，也不碰正被别人锁住的行。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import func, select, text

from app.knowledge import task_names
from app.knowledge.counts import refresh_kb_counts
from app.knowledge.enums import DocumentStage, DocumentStatus
from app.knowledge.ingest.purge import delete_document_objects
from app.knowledge.ingest.stages import TransientStageError, send_task
from app.knowledge.runtime import KnowledgeWorkerContext
from app.knowledge.tables import DocumentTable

__all__ = ["RECONCILE_LIMIT", "ReconcileReport", "reconcile_ingest", "stage_task_for"]

logger = logging.getLogger(__name__)

RECONCILE_LIMIT = 200
STALE_AFTER = timedelta(minutes=2)
UPLOAD_GRACE = timedelta(hours=1)

_STAGE_TASKS: Mapping[DocumentStage, str] = {
    DocumentStage.PARSE: task_names.PARSE_DOCUMENT,
    DocumentStage.FIGURE: task_names.DESCRIBE_FIGURES,
    DocumentStage.CHUNK: task_names.CHUNK_DOCUMENT,
    DocumentStage.EMBED: task_names.EMBED_DOCUMENT,
}


@dataclass(frozen=True, slots=True)
class ReconcileReport:
    stages: int = 0
    purges: int = 0
    expired_uploads: int = 0
    knowledge_bases: int = 0


def stage_task_for(stage: DocumentStage, *, has_ocr_jobs: bool) -> str:
    """ocr 阶段：已经提交过作业就补投轮询，否则补投提交。"""
    if stage is DocumentStage.OCR:
        return task_names.OCR_POLL_DOCUMENT if has_ocr_jobs else task_names.OCR_SUBMIT_DOCUMENT
    return _STAGE_TASKS[stage]


_STALE_STAGES_SQL = """
UPDATE kb_document AS d SET updated_at = now()
FROM (
  SELECT id FROM kb_document
  WHERE status = 'processing' AND stage IS NOT NULL
    AND (lease_until IS NULL OR lease_until < now())
    AND updated_at < now() - CAST(:stale AS interval)
  ORDER BY updated_at
  LIMIT :limit
  FOR UPDATE SKIP LOCKED
) AS picked
WHERE d.id = picked.id
RETURNING d.id, d.stage, d.ocr_jobs IS NOT NULL AS has_ocr_jobs
"""

_STALE_DELETES_SQL = """
UPDATE kb_document AS d SET updated_at = now()
FROM (
  SELECT doc.id FROM kb_document AS doc
  WHERE doc.status = 'deleting' AND doc.updated_at < now() - CAST(:stale AS interval)
    AND NOT EXISTS (
      SELECT 1 FROM knowledge_base AS kb WHERE kb.id = doc.kb_id AND kb.status = 'deleting'
    )
  ORDER BY doc.updated_at
  LIMIT :limit
  FOR UPDATE OF doc SKIP LOCKED
) AS picked
WHERE d.id = picked.id
RETURNING d.id
"""

_STALE_BASES_SQL = """
UPDATE knowledge_base AS kb SET updated_at = now()
FROM (
  SELECT id FROM knowledge_base
  WHERE status = 'deleting' AND updated_at < now() - CAST(:stale AS interval)
  ORDER BY updated_at
  LIMIT :limit
  FOR UPDATE SKIP LOCKED
) AS picked
WHERE kb.id = picked.id
RETURNING kb.id
"""

_DROP_UPLOADS_SQL = """
DELETE FROM kb_document
WHERE id = ANY(CAST(:ids AS uuid[])) AND status = 'uploading'
RETURNING kb_id
"""


async def _send_all(ctx: KnowledgeWorkerContext, tasks: Sequence[tuple[str, uuid.UUID]]) -> None:
    await asyncio.gather(*(send_task(ctx.queue, name, target) for name, target in tasks))


async def _resend_stages(ctx: KnowledgeWorkerContext) -> int:
    params = {"stale": STALE_AFTER, "limit": RECONCILE_LIMIT}
    async with ctx.session_factory() as session:
        result = await session.execute(text(_STALE_STAGES_SQL), params)
        rows = result.all()
        await session.commit()
    tasks = [
        (stage_task_for(DocumentStage(stage), has_ocr_jobs=has_jobs), document_id)
        for document_id, stage, has_jobs in rows
    ]
    await _send_all(ctx, tasks)
    return len(tasks)


async def _resend_ids(ctx: KnowledgeWorkerContext, sql: str, name: str) -> int:
    params = {"stale": STALE_AFTER, "limit": RECONCILE_LIMIT}
    async with ctx.session_factory() as session:
        result = await session.execute(text(sql), params)
        ids = list(result.scalars().all())
        await session.commit()
    await _send_all(ctx, [(name, target) for target in ids])
    return len(ids)


async def _drop_expired_uploads(ctx: KnowledgeWorkerContext) -> int:
    """先删对象、再删行：行是对象还没删完的标记，删对象失败时下一轮接着删。

    删行只认 status = 'uploading'：期间被删除接口改成 deleting 的交给 purge_document。
    计数在删行提交之后用独立事务刷新：同一事务里先锁文档再锁知识库，会和先锁知识库的事务死锁。
    """
    doc = DocumentTable
    age = timedelta(seconds=ctx.settings.knowledge_upload_url_ttl_seconds) + UPLOAD_GRACE
    stmt = (
        select(doc.kb_id, doc.id)
        .where(doc.status == DocumentStatus.UPLOADING.value, doc.created_at < func.now() - age)
        .order_by(doc.created_at)
        .limit(RECONCILE_LIMIT)
    )
    async with ctx.session_factory() as session:
        result = await session.execute(stmt)
        expired = [(kb_id, document_id) for kb_id, document_id in result.all()]
    if not expired:
        return 0
    await delete_document_objects(ctx.storage, expired)
    async with ctx.session_factory() as session:
        params = {"ids": [document_id for _, document_id in expired]}
        kb_ids = list((await session.execute(text(_DROP_UPLOADS_SQL), params)).scalars().all())
        await session.commit()
    await refresh_kb_counts(ctx.session_factory, kb_ids)
    return len(kb_ids)


async def reconcile_ingest(ctx: KnowledgeWorkerContext) -> ReconcileReport:
    """一轮巡检，返回各类补投或清理的条数。对象存储不可用时跳过过期上传的清理，下一轮再试。"""
    stages = await _resend_stages(ctx)
    purges = await _resend_ids(ctx, _STALE_DELETES_SQL, task_names.PURGE_DOCUMENT)
    bases = await _resend_ids(ctx, _STALE_BASES_SQL, task_names.PURGE_KNOWLEDGE_BASE)
    try:
        uploads = await _drop_expired_uploads(ctx)
    except TransientStageError:
        logger.warning("对象存储暂时不可用，过期上传下一轮再清理")
        uploads = 0
    report = ReconcileReport(stages, purges, uploads, bases)
    if stages or purges or uploads or bases:
        logger.info("入库巡检: %s", report)
    return report
