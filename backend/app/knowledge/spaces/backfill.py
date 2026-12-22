"""换模型的回填 embed_backfill_batch（docs/design/knowledge-v1.md 第 9.2 节），在 worker 里执行。

- 凭租约执行，做法同第 6.2 节：认领 → 干活 → 凭令牌提交 → 投递下一步。令牌对不上，说明租约已被
  别人拿走或迁移已被取消，放弃后续动作；重复投递不会出错。
- 回填一页：missing_chunks(after_id=游标, serving_only=True, limit=512)，每 64 条向量化一次，
  write_vectors 写入，同一个事务里推进游标、done_chunks 并续租。只补在服务的分块：首次入库就失败
  的文档不该挡住切换，入库中的新版本由写集合保证写进目标空间。写入时重新锁写集合：迁移被取消
  之后写入一律落空。
- 清理与巡检在 maintenance.py。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from http import HTTPStatus
from itertools import batched
from typing import Any, cast

from sqlalchemy import ColumnElement, CursorResult, exists, func, null, or_, update

from app.knowledge.enums import KnowledgeBaseStatus, MigrationStatus
from app.knowledge.errors import DocumentErrorCode
from app.knowledge.retrieval.models import knowledge_attribution
from app.knowledge.runtime import KnowledgeWorkerContext
from app.knowledge.spaces.state import (
    BACKFILL_STATUSES,
    BackfillStep,
    MigrationEvent,
    backfill_followup,
    backfill_step,
    next_status,
    verify_followup,
)
from app.knowledge.spaces.transitions import send_followups
from app.knowledge.tables import KnowledgeBaseTable, SpaceMigrationTable
from app.knowledge.vectors import ChunkToEmbed, SpaceLayout, missing_chunks, write_vectors
from app.model_hub.domain import (
    AttributionContext,
    EmbedInputKind,
    EmbedRequest,
    EmbedResponse,
    ModelGatewayError,
    UsagePurpose,
)

__all__ = [
    "BACKFILL_PAGE_SIZE",
    "EMBED_BATCH_SIZE",
    "EMBED_RETRY_DELAYS",
    "SWEEP_COUNTDOWN_SECONDS",
    "BackfillOutcome",
    "Lease",
    "claim",
    "describe_error",
    "kb_active",
    "lease_free",
    "release_lease",
    "run_backfill_batch",
]

logger = logging.getLogger(__name__)

BACKFILL_PAGE_SIZE = 512
EMBED_BATCH_SIZE = 64
# 向量化遇到 429、5xx、超时时的退避：最多重试 3 次，用完之后迁移置为 failed
EMBED_RETRY_DELAYS: tuple[float, ...] = (1.0, 4.0, 16.0)
# 一轮补扫写过东西时隔一会儿再扫：让正在入库的文档先写完自己的向量，持续上传时不空转
SWEEP_COUNTDOWN_SECONDS = 5.0
ERROR_DETAIL_MAX_LENGTH = 1024
SPACE_NOT_FOUND_CODE = "EMBEDDING_SPACE_NOT_FOUND"

_M = SpaceMigrationTable
_KB = KnowledgeBaseTable
_BACKFILLING = MigrationStatus.BACKFILLING


# ---------------------------------------------------------------- 租约


@dataclass(frozen=True, slots=True)
class Lease:
    migration_id: uuid.UUID
    token: uuid.UUID
    kb_id: uuid.UUID
    from_space_id: int
    to_space_id: int
    cursor: uuid.UUID | None
    created_by: str


def kb_active() -> ColumnElement[bool]:
    """删除中的库不再回填、校验：它的分块正被清理，向量化纯属浪费。"""
    return exists().where(_KB.id == _M.kb_id, _KB.status == KnowledgeBaseStatus.ACTIVE.value)


def lease_free() -> ColumnElement[bool]:
    return or_(_M.lease_until.is_(None), _M.lease_until < func.now())


def _lease_until(ctx: KnowledgeWorkerContext) -> ColumnElement[datetime]:
    return func.now() + timedelta(seconds=ctx.settings.knowledge_lease_seconds)


async def claim(
    ctx: KnowledgeWorkerContext,
    migration_id: uuid.UUID,
    *,
    statuses: Sequence[MigrationStatus],
    status: MigrationStatus,
) -> Lease | None:
    """认领：状态对得上、没有有效租约、知识库在用时成功，状态置为 status；否则返回 None。

    认领成回填时记下第一次进入回填的时间（之后不再改），换模型的速率按它算（spaces/progress.py）。
    """
    token = uuid.uuid4()
    values: dict[str, Any] = {
        "status": status.value,
        "lease_token": token,
        "lease_until": _lease_until(ctx),
        "updated_at": func.now(),
    }
    if status is _BACKFILLING:
        values["backfill_started_at"] = func.coalesce(_M.backfill_started_at, func.now())
    stmt = (
        update(_M)
        .where(
            _M.id == migration_id,
            _M.status.in_([item.value for item in statuses]),
            lease_free(),
            kb_active(),
        )
        .values(values)
        .returning(_M.kb_id, _M.from_space_id, _M.to_space_id, _M.cursor_chunk_id, _M.created_by)
        .execution_options(synchronize_session=False)
    )
    async with ctx.session_factory() as session:
        row = (await session.execute(stmt)).one_or_none()
        await session.commit()
    if row is None:
        return None
    return Lease(
        migration_id=migration_id,
        token=token,
        kb_id=row.kb_id,
        from_space_id=row.from_space_id,
        to_space_id=row.to_space_id,
        cursor=row.cursor_chunk_id,
        created_by=row.created_by,
    )


async def release_lease(
    ctx: KnowledgeWorkerContext,
    lease: Lease,
    values: Mapping[str, Any],
    *,
    status: MigrationStatus = _BACKFILLING,
) -> bool:
    """凭令牌放掉租约并写入 values；令牌或状态对不上时什么都不改，返回 False。"""
    stmt = (
        update(_M)
        .where(
            _M.id == lease.migration_id, _M.lease_token == lease.token, _M.status == status.value
        )
        .values({**values, "lease_token": None, "lease_until": None, "updated_at": func.now()})
        .execution_options(synchronize_session=False)
    )
    async with ctx.session_factory() as session:
        result = cast(CursorResult[Any], await session.execute(stmt))
        await session.commit()
    return result.rowcount > 0


# ---------------------------------------------------------------- 回填


class BackfillOutcome(StrEnum):
    SKIPPED = "skipped"  # 没认领到：别人在做，或状态已经变了
    LOST = "lost"  # 中途租约被拿走或迁移被取消：放弃，这一批写入随事务回滚
    FAILED = "failed"
    CONTINUE = BackfillStep.CONTINUE.value
    SWEEP = BackfillStep.SWEEP.value
    VERIFY = BackfillStep.VERIFY.value


@dataclass(frozen=True, slots=True)
class _Page:
    layout: SpaceLayout
    chunks: list[ChunkToEmbed]


@dataclass(frozen=True, slots=True)
class _EmbedFailure:
    detail: str


# 一页处理完之后写进迁移行的列
_STEP_VALUES: Mapping[BackfillStep, Mapping[str, Any]] = {
    BackfillStep.CONTINUE: {},
    BackfillStep.SWEEP: {"cursor_chunk_id": None, "sweep_round": _M.sweep_round + 1},
    # 进入新一轮校验：上一轮的评测结果和评测尝试计数（verify.py）都作废，由这一轮重新写
    BackfillStep.VERIFY: {
        "status": next_status(_BACKFILLING, MigrationEvent.VERIFY).value,
        "eval_report": null(),
        "eval_passed": None,
    },
}


def _attribution(lease: Lease, batch: Sequence[ChunkToEmbed]) -> AttributionContext:
    """计量记在发起人名下、带上库。向量发到哪里由空间所选模型的驻留级别决定（第 0 节）。

    一批只来自一个文档时带上文档；跨文档的批不按文档拆开，免得小文档多的库调用数成倍增加。
    """
    documents = {chunk.document_id for chunk in batch}
    return knowledge_attribution(
        lease.created_by,
        kb_id=lease.kb_id,
        document_id=next(iter(documents)) if len(documents) == 1 else None,
        purpose=UsagePurpose.SPACE_BACKFILL,
    )


def describe_error(exc: Exception) -> str:
    """给人看的失败原因：网关错误只取错误码和标题，不带上游原文和地址。"""
    if isinstance(exc, ModelGatewayError):
        return f"{exc.code}: {exc.title}"[:ERROR_DETAIL_MAX_LENGTH]
    return type(exc).__name__


def _retryable(exc: Exception) -> bool:
    if isinstance(exc, ModelGatewayError):
        status = exc.status_code
        return status == HTTPStatus.TOO_MANY_REQUESTS or status >= HTTPStatus.INTERNAL_SERVER_ERROR
    return True  # 超时、连接断开


async def _try_embed(
    ctx: KnowledgeWorkerContext, request: EmbedRequest
) -> EmbedResponse | Exception:
    """只接住向量化本身的错误；别的异常照常抛出，任务失败后由巡检补投。"""
    try:
        async with ctx.session_factory() as session:
            return await ctx.model_hub(session).embed(request)
    except (ModelGatewayError, TimeoutError, ConnectionError) as exc:
        return exc


async def _embed(
    ctx: KnowledgeWorkerContext, request: EmbedRequest, delays: Sequence[float]
) -> tuple[tuple[float, ...], ...] | _EmbedFailure:
    pending = list(delays)
    while True:
        outcome = await _try_embed(ctx, request)
        if isinstance(outcome, EmbedResponse):
            if len(outcome.vectors) != len(request.texts):
                return _EmbedFailure("返回的向量数与分块数不一致")
            return outcome.vectors
        if not pending or not _retryable(outcome):
            return _EmbedFailure(describe_error(outcome))
        delay = pending.pop(0)
        logger.warning("换模型回填向量化失败，%s 秒后重试: %s", delay, describe_error(outcome))
        await asyncio.sleep(delay)


async def _load_page(ctx: KnowledgeWorkerContext, lease: Lease) -> _Page | None:
    """目标空间已经不存在时返回 None。"""
    async with ctx.session_factory() as session:
        space = await ctx.model_hub(session).get_embedding_space(lease.to_space_id)
        if space is None:
            return None
        chunks = await missing_chunks(
            session,
            kb_id=lease.kb_id,
            space_id=lease.to_space_id,
            after_id=lease.cursor,
            serving_only=True,
            limit=BACKFILL_PAGE_SIZE,
        )
    return _Page(SpaceLayout.from_space(space), chunks)


async def _write(
    ctx: KnowledgeWorkerContext,
    lease: Lease,
    layout: SpaceLayout,
    items: Sequence[tuple[ChunkToEmbed, Sequence[float]]],
) -> int | None:
    """写一批向量，同一个事务里推进游标和 done_chunks、续租；租约丢了返回 None，写入一起回滚。"""
    async with ctx.session_factory() as session:
        written = await write_vectors(session, kb_id=lease.kb_id, layout=layout, items=items)
        stmt = (
            update(_M)
            .where(
                _M.id == lease.migration_id,
                _M.lease_token == lease.token,
                _M.status == _BACKFILLING.value,
            )
            .values(
                cursor_chunk_id=items[-1][0].chunk_id,
                done_chunks=_M.done_chunks + written,
                lease_until=_lease_until(ctx),
                updated_at=func.now(),
            )
            .execution_options(synchronize_session=False)
        )
        result = cast(CursorResult[Any], await session.execute(stmt))
        if result.rowcount == 0:
            await session.rollback()
            return None
        await session.commit()
    return written


async def _fail(ctx: KnowledgeWorkerContext, lease: Lease, code: str, detail: str) -> None:
    failed = next_status(_BACKFILLING, MigrationEvent.FAIL).value
    values = {"status": failed, "error_code": code, "error_detail": detail}
    if await release_lease(ctx, lease, values):
        logger.warning("换模型回填失败: migration=%s %s %s", lease.migration_id, code, detail)


async def _finish_page(
    ctx: KnowledgeWorkerContext, lease: Lease, step: BackfillStep
) -> BackfillOutcome:
    if not await release_lease(ctx, lease, _STEP_VALUES[step]):
        return BackfillOutcome.LOST
    if step is BackfillStep.VERIFY:
        followup = verify_followup(lease.migration_id)
    else:
        delay = SWEEP_COUNTDOWN_SECONDS if step is BackfillStep.SWEEP else None
        followup = backfill_followup(lease.migration_id, countdown=delay)
    await send_followups(ctx.queue, [followup])
    logger.info("换模型回填一页: migration=%s step=%s", lease.migration_id, step.value)
    return BackfillOutcome(step.value)


async def run_backfill_batch(
    ctx: KnowledgeWorkerContext,
    migration_id: uuid.UUID,
    *,
    retry_delays: Sequence[float] = EMBED_RETRY_DELAYS,
) -> BackfillOutcome:
    """embed_backfill_batch：处理一页，结束后重新投递自己，或者投递校验。"""
    lease = await claim(ctx, migration_id, statuses=BACKFILL_STATUSES, status=_BACKFILLING)
    if lease is None:
        return BackfillOutcome.SKIPPED
    page = await _load_page(ctx, lease)
    if page is None:
        await _fail(ctx, lease, SPACE_NOT_FOUND_CODE, f"找不到向量空间 {lease.to_space_id}")
        return BackfillOutcome.FAILED
    written = 0
    for batch in batched(page.chunks, EMBED_BATCH_SIZE, strict=False):
        request = EmbedRequest(
            space_id=lease.to_space_id,
            texts=tuple(chunk.text for chunk in batch),
            input_kind=EmbedInputKind.DOCUMENT,
            attribution=_attribution(lease, batch),
        )
        vectors = await _embed(ctx, request, retry_delays)
        if isinstance(vectors, _EmbedFailure):
            await _fail(ctx, lease, DocumentErrorCode.EMBED_FAILED.value, vectors.detail)
            return BackfillOutcome.FAILED
        count = await _write(ctx, lease, page.layout, list(zip(batch, vectors, strict=True)))
        if count is None:
            return BackfillOutcome.LOST
        written += count
    step = backfill_step(
        fetched=len(page.chunks),
        page_size=BACKFILL_PAGE_SIZE,
        round_started=lease.cursor is None,
        written=written,
    )
    return await _finish_page(ctx, lease, step)
