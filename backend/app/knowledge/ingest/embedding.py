"""向量化阶段（docs/design/knowledge-v1.md 第 6.3、7 节）。

每一批都重新读写集合：对其中每个空间（分区不存在时先建），用 missing_chunks 取这个文档本版本
缺向量的分块，每 64 条调一次网关，再用 write_vectors 写入（写入时在锁下再核对一次写集合）。
调网关时不持有任何行锁：读写集合、调网关、写向量各用各的短事务。
每次任务最多处理 512 条，做不完就重新投递自己；全部补齐后在同一个任务里收尾。
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.knowledge import task_names
from app.knowledge.enums import DocumentStage
from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.finalize import FinalizeOutcome, finalize
from app.knowledge.ingest.stages import (
    StageClaim,
    StageFailure,
    TransientStageError,
    advance_stage,
    describe_gateway_error,
    is_transient_gateway_error,
    release_lease,
    renew_lease,
    run_claimed_stage,
    send_task,
)
from app.knowledge.ports import ModelHubPort
from app.knowledge.retrieval.models import knowledge_attribution
from app.knowledge.runtime import KnowledgeWorkerContext
from app.knowledge.spaces.write_set import compute_write_set
from app.knowledge.tables import DocumentTable, KnowledgeBaseTable
from app.knowledge.vectors import (
    ChunkToEmbed,
    SpaceLayout,
    ensure_space_partition,
    missing_chunks,
    write_vectors,
)
from app.model_hub.domain import (
    AttributionContext,
    DataResidency,
    EmbedInputKind,
    EmbedRequest,
    ModelGatewayError,
    UsagePurpose,
)

__all__ = ["EMBED_BATCH_SIZE", "EMBED_RUN_LIMIT", "run_embed_stage"]

logger = logging.getLogger(__name__)

EMBED_BATCH_SIZE = 64
EMBED_RUN_LIMIT = 512
# 第 0 节：外发开关只管解析，向量化发到哪里由所选模型的驻留级别决定，知识库这边不再收紧
EMBED_RESIDENCY = DataResidency.OVERSEAS


@dataclass(frozen=True, slots=True)
class _Target:
    version: int
    attribution: AttributionContext  # 入库向量化记在上传人名下，带库和文档（第 1.3 节）


@dataclass(frozen=True, slots=True)
class _Batch:
    layout: SpaceLayout
    chunks: list[ChunkToEmbed]


async def run_embed_stage(ctx: KnowledgeWorkerContext, document_id: uuid.UUID) -> None:
    async def work(claim: StageClaim) -> None:
        await _embed(ctx, claim)

    await run_claimed_stage(ctx, document_id, DocumentStage.EMBED, work)


async def _embed(ctx: KnowledgeWorkerContext, claim: StageClaim) -> None:
    stmt = select(DocumentTable.build_version, DocumentTable.uploaded_by).where(
        DocumentTable.id == claim.document_id
    )
    async with ctx.session_factory() as session:
        row = (await session.execute(stmt)).one_or_none()
    if row is None:
        return
    build_version, uploaded_by = row
    if build_version is None:
        # 没有正在构建的版本（数据不一致），回到分块阶段重新生成
        await _back_to_chunk(ctx, claim)
        return
    attribution = knowledge_attribution(
        uploaded_by,
        kb_id=claim.kb_id,
        document_id=claim.document_id,
        purpose=UsagePurpose.INGEST_EMBED,
        residency=EMBED_RESIDENCY,
    )
    done = await _embed_missing(ctx, claim, _Target(build_version, attribution))
    if done is None:
        return
    if not done:
        await _continue_later(ctx, claim)
        return
    if await finalize(ctx, claim) is FinalizeOutcome.NEEDS_EMBED:
        await _continue_later(ctx, claim)


async def _embed_missing(
    ctx: KnowledgeWorkerContext, claim: StageClaim, target: _Target
) -> bool | None:
    """True：写集合里的空间都补齐了；False：本次额度用完；None：租约已失效。"""
    layouts: dict[int, SpaceLayout] = {}
    budget = EMBED_RUN_LIMIT
    while budget > 0:
        batch = await _next_batch(ctx, claim, target, layouts, limit=min(EMBED_BATCH_SIZE, budget))
        if batch is None:
            return True
        if not await _write_batch(ctx, claim, target, batch):
            return None
        budget -= len(batch.chunks)
    return False


async def _read_write_set(session: AsyncSession, kb_id: uuid.UUID) -> tuple[int, ...]:
    kb = KnowledgeBaseTable
    stmt = select(kb.space_id, kb.pending_space_id, kb.previous_space_id).where(kb.id == kb_id)
    row = (await session.execute(stmt)).one_or_none()
    if row is None:
        return ()
    space_id, pending_space_id, previous_space_id = row
    return compute_write_set(space_id, pending_space_id, previous_space_id)


async def _layouts(
    hub: ModelHubPort, write_set: Sequence[int], cache: dict[int, SpaceLayout]
) -> list[SpaceLayout]:
    """空间创建后不可修改：布局在一次任务里只查一次。"""
    for space_id in write_set:
        if space_id in cache:
            continue
        space = await hub.get_embedding_space(space_id)
        if space is None:
            raise StageFailure(DocumentErrorCode.EMBED_FAILED, f"向量空间 {space_id} 不存在")
        cache[space_id] = SpaceLayout.from_space(space)
    return [cache[space_id] for space_id in write_set]


async def _ensure_partitions(session: AsyncSession, layouts: Sequence[SpaceLayout]) -> None:
    for layout in layouts:
        await ensure_space_partition(session, layout)


async def _first_missing(
    session: AsyncSession,
    claim: StageClaim,
    version: int,
    layouts: Sequence[SpaceLayout],
    *,
    limit: int,
) -> _Batch | None:
    for layout in layouts:
        chunks = await missing_chunks(
            session,
            kb_id=claim.kb_id,
            space_id=layout.space_id,
            document_id=claim.document_id,
            doc_version=version,
            limit=limit,
        )
        if chunks:
            return _Batch(layout, chunks)
    return None


async def _next_batch(
    ctx: KnowledgeWorkerContext,
    claim: StageClaim,
    target: _Target,
    layouts: dict[int, SpaceLayout],
    *,
    limit: int,
) -> _Batch | None:
    """重新读写集合，按「服务空间、迁移目标、保留期空间」的顺序找第一个还缺向量的空间。"""
    async with ctx.session_factory() as session:
        write_set = await _read_write_set(session, claim.kb_id)
        resolved = await _layouts(ctx.model_hub(session), write_set, layouts)
        # 建分区的 DDL 会短暂锁住父表：建完马上提交
        await _ensure_partitions(session, resolved)
        await session.commit()
        return await _first_missing(session, claim, target.version, resolved, limit=limit)


def _gateway_failure(exc: ModelGatewayError) -> Exception:
    detail = "向量化失败：" + describe_gateway_error(exc)
    if is_transient_gateway_error(exc):
        return TransientStageError(DocumentErrorCode.EMBED_FAILED, detail)
    return StageFailure(DocumentErrorCode.EMBED_FAILED, detail)


async def _vectors(
    ctx: KnowledgeWorkerContext, target: _Target, batch: _Batch
) -> tuple[tuple[float, ...], ...]:
    request = EmbedRequest(
        space_id=batch.layout.space_id,
        texts=tuple(chunk.text for chunk in batch.chunks),
        input_kind=EmbedInputKind.DOCUMENT,
        attribution=target.attribution,
    )
    async with ctx.session_factory() as session:
        try:
            response = await ctx.model_hub(session).embed(request)
        except ModelGatewayError as exc:
            raise _gateway_failure(exc) from exc
        except TimeoutError as exc:
            raise TransientStageError(DocumentErrorCode.EMBED_FAILED, "向量化超时") from exc
    if len(response.vectors) != len(batch.chunks):
        raise StageFailure(DocumentErrorCode.EMBED_FAILED, "返回的向量数和分块数不一致")
    return response.vectors


async def _write_batch(
    ctx: KnowledgeWorkerContext, claim: StageClaim, target: _Target, batch: _Batch
) -> bool:
    """写入一批并续租，在同一个事务里：租约失效时整批回滚，返回 False。"""
    vectors = await _vectors(ctx, target, batch)
    items = list(zip(batch.chunks, vectors, strict=True))
    async with ctx.session_factory() as session:
        try:
            await write_vectors(session, kb_id=claim.kb_id, layout=batch.layout, items=items)
        except ValueError as exc:
            raise StageFailure(
                DocumentErrorCode.EMBED_FAILED, "向量和向量空间的维度不一致"
            ) from exc
        lease = ctx.settings.knowledge_lease_seconds
        if not await renew_lease(session, claim, lease_seconds=lease):
            return False
        await session.commit()
    return True


async def _continue_later(ctx: KnowledgeWorkerContext, claim: StageClaim) -> None:
    """做完一批、取得了进展：放开租约、attempts 归零，再投递自己接着做。"""
    async with ctx.session_factory() as session:
        released = await release_lease(session, claim, reset_attempts=True)
        await session.commit()
    if released:
        await send_task(ctx.queue, task_names.EMBED_DOCUMENT, claim.document_id)


async def _back_to_chunk(ctx: KnowledgeWorkerContext, claim: StageClaim) -> None:
    async with ctx.session_factory() as session:
        moved = await advance_stage(session, claim, DocumentStage.CHUNK)
        await session.commit()
    if moved:
        logger.warning("文档 %s 没有正在构建的版本，回到分块阶段", claim.document_id)
        await send_task(ctx.queue, task_names.CHUNK_DOCUMENT, claim.document_id)
