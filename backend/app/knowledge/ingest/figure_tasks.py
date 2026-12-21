"""图片理解任务：describe_figures（docs/design/knowledge-figures-v1.md 第 5.4 节）。

注册方式同 ocr_tasks.py：任务名取自 task_names，用 register_task 注册，函数体只调
run_knowledge_task(某阶段)。worker/celery_app.py 的 task_routes 把 describe_ 开头的任务分到
ingest-ocr 队列：都是外部调用，和 OCR 共用限流。

- 参数是 str(document_id)；不合法的 id 记日志后忽略，不重试。
- 登记 autoretry_for=TransientStageError：blocks.json、figures.json 读写暂时失败时由 Celery
  按 BaseTask 的退避重试，重试是否用完由 stages.run_claimed_stage 按认领次数判断。
  单张图的可重试错误不走这里：阶段自己记在 figures.json 里，带退避重新投递。
"""

from __future__ import annotations

import logging
import uuid

from app.core.worker_runtime import register_task
from app.knowledge import task_names
from app.knowledge.ingest import figure_stage
from app.knowledge.ingest.stages import MAX_STAGE_RETRIES, TransientStageError
from app.knowledge.runtime import run_knowledge_task

__all__ = ["describe_figures"]

logger = logging.getLogger(__name__)

_RETRY_ON: tuple[type[BaseException], ...] = (TransientStageError,)


def _parse_id(raw: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(raw)
    except (ValueError, TypeError, AttributeError):
        logger.warning("忽略不合法的 id: %r", raw)
        return None


@register_task(task_names.DESCRIBE_FIGURES, autoretry_for=_RETRY_ON, max_retries=MAX_STAGE_RETRIES)
def describe_figures(document_id: str) -> None:
    parsed = _parse_id(document_id)
    if parsed is None:
        return
    target: uuid.UUID = parsed
    run_knowledge_task(lambda ctx: figure_stage.run_figure_stage(ctx, target))
