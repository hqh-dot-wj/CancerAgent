"""OCR 任务（K5）：ocr_submit_document、ocr_poll_document。

注册方式同 ingest/tasks.py：任务名取自 task_names，用 register_task 注册，函数体只调
run_knowledge_task(某阶段)。名字以 app.knowledge.tasks.ocr_ 开头，worker/celery_app.py 的
task_routes 按前缀把它们分到 ingest-ocr 队列，和解析、向量化互不占槽。

- 参数是 str(document_id)；不合法的 id 记日志后忽略，不重试。
- 登记 autoretry_for=TransientStageError：可重试的错误由 Celery 按 BaseTask 的退避重试，
  重试是否用完由 stages.run_claimed_stage 按认领次数判断。
"""

from __future__ import annotations

import logging
import uuid

from app.core.worker_runtime import register_task
from app.knowledge import task_names
from app.knowledge.ingest import ocr_stage
from app.knowledge.ingest.stages import MAX_STAGE_RETRIES, TransientStageError
from app.knowledge.runtime import run_knowledge_task

__all__ = ["ocr_poll_document", "ocr_submit_document"]

logger = logging.getLogger(__name__)

_RETRY_ON: tuple[type[BaseException], ...] = (TransientStageError,)


def _parse_id(raw: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(raw)
    except (ValueError, TypeError, AttributeError):
        logger.warning("忽略不合法的 id: %r", raw)
        return None


@register_task(
    task_names.OCR_SUBMIT_DOCUMENT, autoretry_for=_RETRY_ON, max_retries=MAX_STAGE_RETRIES
)
def ocr_submit_document(document_id: str) -> None:
    parsed = _parse_id(document_id)
    if parsed is None:
        return
    target: uuid.UUID = parsed
    run_knowledge_task(lambda ctx: ocr_stage.run_ocr_submit_stage(ctx, target))


@register_task(task_names.OCR_POLL_DOCUMENT, autoretry_for=_RETRY_ON, max_retries=MAX_STAGE_RETRIES)
def ocr_poll_document(document_id: str) -> None:
    parsed = _parse_id(document_id)
    if parsed is None:
        return
    target: uuid.UUID = parsed
    run_knowledge_task(lambda ctx: ocr_stage.run_ocr_poll_stage(ctx, target))
