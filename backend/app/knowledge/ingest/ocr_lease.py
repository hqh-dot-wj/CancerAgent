"""OCR 阶段凭租约的写回与轮询等待（docs/design/knowledge-v1.md 第 4.5、6.2 节）。

每次提交、轮询都会刷新句柄：写回前必须确认租约还在自己手里，条件同 stages 里的写操作
（令牌对得上、文档仍是 processing）。stages 没有公开「凭租约写任意列」的函数，这里自己写一条。
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import timedelta
from typing import Any

from sqlalchemy import func, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.knowledge import task_names
from app.knowledge.enums import DocumentStatus
from app.knowledge.ingest.ocr_state import OcrJobs
from app.knowledge.ingest.stages import StageClaim, release_lease, send_task
from app.knowledge.runtime import KnowledgeWorkerContext
from app.knowledge.tables import DocumentTable

__all__ = ["POLL_CLAIM_SLACK_SECONDS", "commit_state", "save_state", "wait_and_poll"]

logger = logging.getLogger(__name__)

# 轮询任务的 countdown 比租约保留期多一点：两边时钟有偏差时，任务到了租约也已经放开
POLL_CLAIM_SLACK_SECONDS = 2


async def save_state(
    session: AsyncSession,
    ctx: KnowledgeWorkerContext,
    claim: StageClaim,
    state: OcrJobs,
    *,
    report: Mapping[str, Any] | None = None,
) -> bool:
    """写回 ocr_jobs（可带上 parse_report）并续租，不提交。False 表示租约已丢，调用方回滚。"""
    values: dict[str, Any] = {
        "ocr_jobs": state.dump(),
        "lease_until": func.now() + timedelta(seconds=ctx.settings.knowledge_lease_seconds),
        "updated_at": func.now(),
    }
    if report is not None:
        values["parse_report"] = dict(report)
    doc = DocumentTable
    stmt = (
        update(doc)
        .where(
            doc.id == claim.document_id,
            doc.lease_token == claim.token,
            doc.status == DocumentStatus.PROCESSING.value,
        )
        .values(**values)
        .returning(doc.id)
        .execution_options(synchronize_session=False)
    )
    return (await session.execute(stmt)).first() is not None


async def commit_state(ctx: KnowledgeWorkerContext, claim: StageClaim, state: OcrJobs) -> bool:
    async with ctx.session_factory() as session:
        if not await save_state(session, ctx, claim, state):
            logger.info("文档 %s 的租约已失效，放弃写回 OCR 作业", claim.document_id)
            return False
        await session.commit()
    return True


async def wait_and_poll(ctx: KnowledgeWorkerContext, claim: StageClaim) -> None:
    """取得了进展：放开租约、attempts 归零，租约保留到下次轮询（巡检在那之前不补投），再投递。"""
    wait = ctx.settings.knowledge_ocr_poll_seconds
    async with ctx.session_factory() as session:
        released = await release_lease(session, claim, hold_seconds=wait, reset_attempts=True)
        await session.commit()
    if released:
        countdown = wait + POLL_CLAIM_SLACK_SECONDS
        await send_task(
            ctx.queue, task_names.OCR_POLL_DOCUMENT, claim.document_id, countdown=countdown
        )
