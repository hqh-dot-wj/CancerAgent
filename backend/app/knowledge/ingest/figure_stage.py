"""图片理解阶段（docs/design/knowledge-figures-v1.md 第 1、5、8 节）：调视觉模型把图片转成文字。

解析或 OCR 阶段把处理好的图存进 parsed/{doc}/figures/{sha256}，块序列里有 FIGURE 块就进这个阶段。
每次任务（认领、续租、先提交再投递，按 knowledge-v1.md 第 6.2 节）：

1. 读文档和知识库的设置；读 blocks.json（它的 sha256 是 source）和 figures.json，续接或开始新的
   一轮（规则见 figures/plan.py）。
2. 图片理解关了、不许外发或没有模型：剩下的记 skipped/disabled，直接收尾（新的一轮不沿用旧描述）。
3. 按文档顺序取最多 FIGURE_BATCH_SIZE 张 pending，按 knowledge_figure_concurrency 并发：
   读图 → 调 chat（每次调用各开一个会话）→ 解析。每处理完一张就凭租约（顺带续租）整份写回
   figures.json：崩溃后重来，只会重复调用当时正在调的几张图。
4. 网关拒绝：剩下的全部 skipped/rejected，收尾。还有 pending 且总时长没超：放开租约、attempts
   归零，提交后重新投递自己，本批有可重试的错误时带退避；总时长超了：剩下的记 timeout，收尾。
5. 收尾：parse_report 加识别统计与告警，凭租约推进到 chunk，同一事务里把 figures.json 标成
   已收尾，提交后投递分块。

单张图失败不让文档失败（错误分类见 figures/outcome.py）；只有 blocks.json、figures.json 的读写
失败按 TransientStageError、StageFailure 走 run_claimed_stage 的流程。
"""

from __future__ import annotations

import asyncio
import base64
import logging
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, select

from app.core.errors import AppError
from app.core.storage import (
    ObjectNotFoundError,
    parsed_blocks_key,
    parsed_figure_key,
    parsed_figures_key,
)
from app.core.utils import gather_bounded, sha256_hex
from app.knowledge import task_names
from app.knowledge.enums import DocumentStage, FigureMode
from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.figures.context import FigureContext, figure_contexts
from app.knowledge.ingest.figures.images import sniff_mime
from app.knowledge.ingest.figures.outcome import (
    CALL_ERROR,
    CALL_TIMEOUT,
    IMAGE_INVALID,
    IMAGE_MISSING,
    IMAGE_UNAVAILABLE,
    Failed,
    Outcome,
    Rejected,
    classify_error,
    response_outcome,
)
from app.knowledge.ingest.figures.plan import (
    CallTarget,
    apply_outcome,
    figure_occurrences,
    figure_report,
    has_pending,
    is_timed_out,
    mark_finished,
    next_batch,
    retry_countdown,
    settle_pending,
    start_round,
    with_item,
)
from app.knowledge.ingest.figures.prompt import FIGURE_PROMPT_VERSION, build_request
from app.knowledge.ingest.figures.state import (
    FigureItem,
    FiguresFile,
    FigureStatus,
    SkipReason,
    dump_figures,
    load_figures,
)
from app.knowledge.ingest.parsing import Block, load_blocks
from app.knowledge.ingest.stages import (
    StageClaim,
    StageFailure,
    TransientStageError,
    advance_stage,
    read_object,
    release_lease,
    renew_lease,
    run_claimed_stage,
    send_task,
    write_object,
)
from app.knowledge.retrieval.models import knowledge_attribution
from app.knowledge.runtime import KnowledgeWorkerContext
from app.knowledge.tables import DocumentTable, KnowledgeBaseTable
from app.model_hub.domain import DataResidency, ImagePart, UsagePurpose

__all__ = ["run_figure_stage"]

logger = logging.getLogger(__name__)

JSON_CONTENT_TYPE = "application/json"
# 退避重投时任务的 countdown 比租约保留期多一点：两边时钟有偏差时，任务到了租约也已经放开
REDELIVER_SLACK_SECONDS = 2


@dataclass(frozen=True, slots=True)
class _Source:
    uploaded_by: str
    report: Mapping[str, Any]
    enabled: bool  # 开了图片理解、允许外发、有模型
    target: str
    limit: int  # 知识库的 figure_max_per_document
    residency: DataResidency
    now: float  # 读取时的数据库时间（Unix 秒）


@dataclass(frozen=True, slots=True)
class _Run:
    claim: StageClaim
    source: _Source
    call: CallTarget
    occurrences: Mapping[str, int]  # 每张图出现的处数，键按文档顺序
    contexts: Mapping[str, FigureContext]
    clock: float  # 读取设置时的 time.monotonic()

    @property
    def document_id(self) -> str:
        return str(self.claim.document_id)

    def now(self) -> float:
        """以数据库时间为准往后推：判断总时长时不受本机时钟偏差影响。"""
        return self.source.now + time.monotonic() - self.clock


@dataclass(slots=True)
class _Progress:
    """一批里各张图共享的进度；写 figures.json 在锁里串行，保证后写的总是更全的一份。"""

    figures: FiguresFile
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    rejected: str | None = None  # 网关拒绝的原因码
    retry_attempts: int = 0  # 本批留在 pending 的图里最多试过几次：决定退避多久
    lost: bool = False  # 租约已丢
    error: TransientStageError | None = None  # 写 figures.json 失败

    @property
    def stopped(self) -> bool:
        """还没开始调用的图不再调：租约丢了、写失败了，或者已经被网关拒绝。"""
        return self.lost or self.error is not None or self.rejected is not None

    def note(self, outcome: Outcome, item: FigureItem) -> None:
        if isinstance(outcome, Rejected) and self.rejected is None:
            self.rejected = outcome.code
        if item.status is FigureStatus.PENDING:
            self.retry_attempts = max(self.retry_attempts, item.attempts)


# ---------------------------------------------------------------- 入口


async def run_figure_stage(ctx: KnowledgeWorkerContext, document_id: uuid.UUID) -> None:
    """解析、OCR 阶段，自己（一批做完还有剩），手动重试和巡检都投递它。"""

    async def work(claim: StageClaim) -> None:
        await _describe(ctx, claim)

    await run_claimed_stage(ctx, document_id, DocumentStage.FIGURE, work)


async def _describe(ctx: KnowledgeWorkerContext, claim: StageClaim) -> None:
    source = await _load_source(ctx, claim)
    if source is None:
        return
    document_id = str(claim.document_id)
    raw = await read_object(
        ctx.storage, parsed_blocks_key(document_id), missing="解析结果不存在，请重新解析"
    )
    blocks = _decode_blocks(raw)
    occurrences = figure_occurrences(blocks)
    # 关着时新的一轮不沿用旧描述：和解析时就关着（不放 FIGURE 块、没有描述）的结果一致
    call = CallTarget(source.target if source.enabled else "", FIGURE_PROMPT_VERSION)
    run = _Run(claim, source, call, occurrences, figure_contexts(blocks), time.monotonic())
    figures = start_round(
        await _read_figures(ctx, document_id),
        source=sha256_hex(raw),
        now=source.now,
        order=tuple(occurrences),
        call=call,
        limit=source.limit,
    )
    await _advance(ctx, run, figures)


async def _advance(ctx: KnowledgeWorkerContext, run: _Run, figures: FiguresFile) -> None:
    if not run.source.enabled:
        logger.info("文档 %s 的知识库没开图片理解或没有模型，图片跳过", run.document_id)
        disabled = settle_pending(figures, FigureStatus.SKIPPED, reason=SkipReason.DISABLED)
        await _finish(ctx, run, disabled)
        return
    if is_timed_out(figures, run.now(), ctx.settings.knowledge_figure_timeout_seconds):
        await _finish(ctx, run, settle_pending(figures, FigureStatus.TIMEOUT))
        return
    progress = await _run_batch(ctx, run, figures, next_batch(figures))
    if progress is not None:
        await _after_batch(ctx, run, progress)


# ---------------------------------------------------------------- 读设置与中间结果


async def _load_source(ctx: KnowledgeWorkerContext, claim: StageClaim) -> _Source | None:
    doc, kb = DocumentTable, KnowledgeBaseTable
    stmt = (
        select(
            doc.uploaded_by,
            doc.parse_report,
            kb.figure_mode,
            kb.figure_model_or_route,
            kb.figure_max_per_document,
            kb.allow_external_parse,
            func.now(),
        )
        .join(kb, kb.id == doc.kb_id)
        .where(doc.id == claim.document_id)
    )
    async with ctx.session_factory() as session:
        row = (await session.execute(stmt)).one_or_none()
    if row is None:
        return None
    uploaded_by, report, mode, route, limit, external, now = row
    target = route or ctx.settings.knowledge_figure_default_route
    return _Source(
        uploaded_by=uploaded_by,
        report=dict(report or {}),
        enabled=mode == FigureMode.DESCRIBE.value and bool(external) and bool(target),
        target=target,
        limit=limit,
        # 第 7 节：图片会发给外部模型，和 OCR 外发同一个开关；网关的驻留检查把最后一关
        residency=DataResidency.DOMESTIC if external else DataResidency.INTERNAL,
        now=now.timestamp(),
    )


def _decode_blocks(raw: bytes) -> tuple[Block, ...]:
    try:
        doc, _ = load_blocks(raw)
    except ValueError as exc:
        raise StageFailure(DocumentErrorCode.PARSE_FAILED, "解析结果已损坏，请重新解析") from exc
    return doc.blocks


async def _read_figures(ctx: KnowledgeWorkerContext, document_id: str) -> FiguresFile | None:
    """不存在或读不懂：None，开始新的一轮；对象存储暂时不可用：可重试。"""
    key = parsed_figures_key(document_id)
    try:
        raw = await ctx.storage.get_bytes(key)
    except ObjectNotFoundError:
        return None
    except Exception as exc:
        logger.warning("读对象失败: %s", key, exc_info=True)
        raise TransientStageError(DocumentErrorCode.STORAGE_ERROR, "对象存储暂时不可用") from exc
    try:
        return load_figures(raw)
    except ValueError:
        logger.warning("文档 %s 的 figures.json 读不懂，开始新的一轮", document_id)
        return None


async def _write_figures(ctx: KnowledgeWorkerContext, run: _Run, figures: FiguresFile) -> None:
    key = parsed_figures_key(run.document_id)
    await write_object(ctx.storage, key, dump_figures(figures), content_type=JSON_CONTENT_TYPE)


# ---------------------------------------------------------------- 一批：并发描述、逐张写回


async def _run_batch(
    ctx: KnowledgeWorkerContext, run: _Run, figures: FiguresFile, batch: list[str]
) -> _Progress | None:
    """返回 None 表示租约已丢，放弃后续动作。"""
    progress = _Progress(figures)

    async def one(digest: str) -> None:
        await _describe_one(ctx, run, progress, digest)

    await gather_bounded(batch, one, concurrency=ctx.settings.knowledge_figure_concurrency)
    if progress.error is not None:
        raise progress.error
    if progress.lost:
        logger.info("文档 %s 的租约已失效，放弃图片识别", run.document_id)
        return None
    return progress


async def _describe_one(
    ctx: KnowledgeWorkerContext, run: _Run, progress: _Progress, digest: str
) -> None:
    if progress.stopped:
        return
    outcome = await _call_model(ctx, run, digest)
    async with progress.lock:
        if progress.lost or progress.error is not None:
            return
        item = apply_outcome(progress.figures.items[digest], outcome, run.call)
        progress.figures = with_item(progress.figures, digest, item)
        progress.note(outcome, item)
        await _checkpoint(ctx, run, progress)


async def _checkpoint(ctx: KnowledgeWorkerContext, run: _Run, progress: _Progress) -> None:
    """凭租约整份写回 figures.json：先续租（行锁持有到提交），写完再提交。"""
    lease = ctx.settings.knowledge_lease_seconds
    try:
        async with ctx.session_factory() as session:
            if not await renew_lease(session, run.claim, lease_seconds=lease):
                progress.lost = True
                return
            await _write_figures(ctx, run, progress.figures)
            await session.commit()
    except TransientStageError as error:
        progress.error = error


async def _read_image(ctx: KnowledgeWorkerContext, run: _Run, digest: str) -> ImagePart | Failed:
    try:
        key = parsed_figure_key(run.document_id, digest)
    except ValueError:
        return Failed(IMAGE_INVALID)
    try:
        data = await ctx.storage.get_bytes(key)
    except ObjectNotFoundError:
        return Failed(IMAGE_MISSING)
    except Exception:
        logger.warning("读图片失败: %s", key, exc_info=True)
        return Failed(IMAGE_UNAVAILABLE, retryable=True)
    mime = sniff_mime(data)
    if mime is None:
        return Failed(IMAGE_INVALID)
    return ImagePart(base64_data=base64.b64encode(data).decode("ascii"), mime_type=mime)


async def _call_model(ctx: KnowledgeWorkerContext, run: _Run, digest: str) -> Outcome:
    """读图、调一次 chat、解析。异常只记错误码：detail 可能带上游原文。"""
    image = await _read_image(ctx, run, digest)
    if isinstance(image, Failed):
        return image
    attribution = knowledge_attribution(
        run.source.uploaded_by,
        kb_id=run.claim.kb_id,
        document_id=run.claim.document_id,
        purpose=UsagePurpose.FIGURE_DESCRIBE,
        residency=run.source.residency,
    )
    context = run.contexts.get(digest, FigureContext())
    request = build_request(
        target=run.call.target, image=image, context=context, attribution=attribution
    )
    try:
        async with ctx.session_factory() as session:
            response = await ctx.model_hub(session).chat(request)
    except AppError as exc:
        logger.info("文档 %s 的图片 %s 识别失败: %s", run.document_id, digest, exc.code)
        return classify_error(exc)
    except TimeoutError:
        return Failed(CALL_TIMEOUT, retryable=True)
    except Exception:
        logger.exception("文档 %s 的图片 %s 识别时出现意外错误", run.document_id, digest)
        return Failed(CALL_ERROR, retryable=True)
    return response_outcome(response)


# ---------------------------------------------------------------- 一批之后：收尾或接着做


async def _after_batch(ctx: KnowledgeWorkerContext, run: _Run, progress: _Progress) -> None:
    figures = progress.figures
    timeout = ctx.settings.knowledge_figure_timeout_seconds
    if progress.rejected is not None:
        logger.info("文档 %s 的图片理解被网关拒绝（%s）", run.document_id, progress.rejected)
        rejected = settle_pending(
            figures, FigureStatus.SKIPPED, reason=SkipReason.REJECTED, error=progress.rejected
        )
        await _finish(ctx, run, rejected)
    elif not has_pending(figures):
        await _finish(ctx, run, figures)
    elif is_timed_out(figures, run.now(), timeout):
        logger.warning("文档 %s 的图片理解超过 %s 秒，剩下的图不再识别", run.document_id, timeout)
        await _finish(ctx, run, settle_pending(figures, FigureStatus.TIMEOUT))
    else:
        await _continue_later(ctx, run, progress.retry_attempts)


async def _continue_later(ctx: KnowledgeWorkerContext, run: _Run, retry_attempts: int) -> None:
    """取得了进展：放开租约、attempts 归零，提交后重新投递自己。

    本批有可重试的错误时先等一会儿：租约保留到那时（巡检在那之前不补投），任务的 countdown 稍长。
    """
    hold = retry_countdown(retry_attempts) if retry_attempts else None
    async with ctx.session_factory() as session:
        released = await release_lease(session, run.claim, hold_seconds=hold, reset_attempts=True)
        await session.commit()
    if not released:
        return
    countdown = hold + REDELIVER_SLACK_SECONDS if hold is not None else None
    await send_task(
        ctx.queue, task_names.DESCRIBE_FIGURES, run.claim.document_id, countdown=countdown
    )


async def _finish(ctx: KnowledgeWorkerContext, run: _Run, figures: FiguresFile) -> None:
    """凭租约推进到分块（行锁持有到提交），同一事务里写回已收尾的 figures.json，提交后投递分块。"""
    report = figure_report(run.source.report, figures, run.occurrences)
    values = {"parse_report": report}
    async with ctx.session_factory() as session:
        if not await advance_stage(session, run.claim, DocumentStage.CHUNK, values=values):
            logger.info("文档 %s 的租约已失效，放弃图片识别结果", run.document_id)
            return
        await _write_figures(ctx, run, mark_finished(figures))
        await session.commit()
    logger.info("文档 %s 图片识别完成，进入分块阶段", run.document_id)
    await send_task(ctx.queue, task_names.CHUNK_DOCUMENT, run.claim.document_id)
