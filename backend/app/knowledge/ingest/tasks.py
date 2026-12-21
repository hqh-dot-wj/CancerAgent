"""入库任务（K2）：parse_document、chunk_document、embed_document、purge_document、
purge_knowledge_base、retokenize_knowledge_base、reconcile_ingest。

任务名取自 app.knowledge.task_names，用 app.core.worker_runtime.register_task 注册，
函数体只调 app.knowledge.runtime.run_knowledge_task(某阶段)。

- 参数都是字符串：文档、知识库的 id 写成 str(uuid)；不合法的 id 记日志后忽略，不重试。
- 阶段任务和删除任务登记 autoretry_for=TransientStageError：可重试的错误由 Celery 按
  BaseTask 的退避重试；阶段任务的重试是否用完，由 stages.run_claimed_stage 按认领次数判断。
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import asdict

from app.core.worker_runtime import register_task
from app.knowledge import task_names
from app.knowledge.ingest import chunk_stage, embedding, parse_stage, purge, reconcile
from app.knowledge.ingest.stages import MAX_STAGE_RETRIES, TransientStageError
from app.knowledge.runtime import KnowledgeWorkerContext, run_knowledge_task

__all__ = [
    "chunk_document",
    "embed_document",
    "parse_document",
    "purge_document",
    "purge_knowledge_base",
    "reconcile_ingest",
    "retokenize_knowledge_base",
]

logger = logging.getLogger(__name__)

_RETRY_ON: tuple[type[BaseException], ...] = (TransientStageError,)

type _Job = Callable[[KnowledgeWorkerContext, uuid.UUID], Awaitable[object]]


def _parse_id(raw: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(raw)
    except (ValueError, TypeError, AttributeError):
        logger.warning("忽略不合法的 id: %r", raw)
        return None


def _run_for(raw_id: str, job: _Job) -> None:
    parsed = _parse_id(raw_id)
    if parsed is None:
        return
    target: uuid.UUID = parsed
    run_knowledge_task(lambda ctx: job(ctx, target))


@register_task(task_names.PARSE_DOCUMENT, autoretry_for=_RETRY_ON, max_retries=MAX_STAGE_RETRIES)
def parse_document(document_id: str) -> None:
    _run_for(document_id, parse_stage.run_parse_stage)


@register_task(task_names.CHUNK_DOCUMENT, autoretry_for=_RETRY_ON, max_retries=MAX_STAGE_RETRIES)
def chunk_document(document_id: str) -> None:
    _run_for(document_id, chunk_stage.run_chunk_stage)


@register_task(task_names.EMBED_DOCUMENT, autoretry_for=_RETRY_ON, max_retries=MAX_STAGE_RETRIES)
def embed_document(document_id: str) -> None:
    _run_for(document_id, embedding.run_embed_stage)


@register_task(task_names.PURGE_DOCUMENT, autoretry_for=_RETRY_ON, max_retries=MAX_STAGE_RETRIES)
def purge_document(document_id: str) -> None:
    _run_for(document_id, purge.purge_document)


@register_task(
    task_names.PURGE_KNOWLEDGE_BASE, autoretry_for=_RETRY_ON, max_retries=MAX_STAGE_RETRIES
)
def purge_knowledge_base(kb_id: str) -> None:
    _run_for(kb_id, purge.purge_knowledge_base)


@register_task(task_names.RETOKENIZE_KNOWLEDGE_BASE)
def retokenize_knowledge_base(kb_id: str, after: str = "") -> None:
    """after 是上一次做到的分块 id（游标），第一次投递时不带。"""
    cursor = _parse_id(after) if after else None

    async def job(ctx: KnowledgeWorkerContext, target: uuid.UUID) -> bool:
        return await chunk_stage.retokenize_knowledge_base(ctx, target, after=cursor)

    _run_for(kb_id, job)


@register_task(task_names.RECONCILE_INGEST)
def reconcile_ingest() -> dict[str, int]:
    """返回各类补投或清理的条数，进 Celery 结果便于排查。"""
    report = run_knowledge_task(reconcile.reconcile_ingest)
    return asdict(report)
