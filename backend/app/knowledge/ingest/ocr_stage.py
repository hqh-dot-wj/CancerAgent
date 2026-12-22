"""OCR 阶段（docs/design/knowledge-v1.md 第 4.4、4.5、6 节）：提交、轮询、合并与失败处理。

提交、轮询两个任务走同一套流程，按 ocr_jobs（结构见 ocr_state.py）决定做什么：

- 还有页没送出去（新文档；重试时作废了失败、超时的作业；提交中途崩溃）：按页数、字节上限拆作业，
  逐个提交，每拿到一个句柄就凭租约落库；全部送出后放开租约并保留到下次轮询（巡检在那之前不补投），
  投递轮询任务。
- 都送出去了：逐个轮询没完成的作业，每次都凭租约写回刷新后的句柄；成功的作业先把归一化结果写进
  parsed/{doc}/ocr/{n}.json 再落库。全部成功就和 local.json 按页合并（开了图片理解时先裁出 OCR
  页上的图，见 ocr_figures.py），进入分块。
- 任一作业失败：OCR_FAILED；本轮第一次提交起超过 knowledge_ocr_timeout_seconds：OCR_TIMEOUT。
- 可重试的错误（错误分类见 ocr_gateway.py）：这次调用已经有进展时不算失败，落库后等下一轮；
  没有进展才交给 Celery 重试。

崩溃窗口：拿到句柄到落库之间（一次 UPDATE）崩溃，上游的作业成了孤儿，之后会重提这几页，最多多扣
一个作业的费；轮询拿到终态到落库之间崩溃，下一次用旧句柄再查，模型中心的计量会多记一次。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select

from app.core.storage import (
    parsed_blocks_key,
    parsed_local_key,
    parsed_markdown_key,
    parsed_ocr_key,
)
from app.knowledge.enums import DocumentStage
from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.figure_store import next_stage_after
from app.knowledge.ingest.ocr_figures import OcrFigureSource, merge_with_figures
from app.knowledge.ingest.ocr_gateway import GatewayRejectedError, poll_job, submit_job
from app.knowledge.ingest.ocr_lease import commit_state, save_state, wait_and_poll
from app.knowledge.ingest.ocr_merge import (
    OCR_JOB_MAX_BYTES,
    JobOutput,
    JobPiece,
    OcrJobTooLargeError,
    dump_job_output,
    fallback_document,
    fallback_report,
    has_text,
    is_timed_out,
    iter_job_pieces,
    job_output,
    load_job_output,
    ocr_report,
    page_groups,
    piece_builder,
)
from app.knowledge.ingest.ocr_state import OcrJob, OcrJobs
from app.knowledge.ingest.parsing import (
    ParsedDocument,
    ParseError,
    dump_blocks,
    extension_of,
    load_blocks,
    render_markdown,
)
from app.knowledge.ingest.parsing.planner import NO_ROUTE_REASON
from app.knowledge.ingest.stages import (
    StageClaim,
    StageFailure,
    TransientStageError,
    advance_stage,
    fail_stage,
    read_object,
    run_claimed_stage,
    send_task,
    write_object,
)
from app.knowledge.retrieval.models import knowledge_attribution
from app.knowledge.runtime import KnowledgeWorkerContext
from app.knowledge.tables import DocumentTable, KnowledgeBaseTable
from app.model_hub.domain import (
    AsyncJobStatus,
    DataResidency,
    DocumentParseJobRequest,
    DocumentParseJobResult,
    UsagePurpose,
)

__all__ = ["run_ocr_poll_stage", "run_ocr_submit_stage"]

logger = logging.getLogger(__name__)

JSON_CONTENT_TYPE = "application/json"
MARKDOWN_CONTENT_TYPE = "text/markdown; charset=utf-8"
_PDF_EXTENSION = ".pdf"
_JOB_FILE_STEM = "ocr"  # 送上游的文件名只带序号和扩展名，不外发原文件名


@dataclass(frozen=True, slots=True)
class _Source:
    name: str
    storage_key: str
    uploaded_by: str
    route: str
    residency: DataResidency
    ocr_jobs: Mapping[str, Any] | None
    report: Mapping[str, Any]
    now: datetime


@dataclass(frozen=True, slots=True)
class _Run:
    claim: StageClaim
    source: _Source
    local: ParsedDocument  # local.ocr_pages 是要送 OCR 的页

    @property
    def document_id(self) -> str:
        return str(self.claim.document_id)

    @property
    def whole_file(self) -> bool:
        return bool(self.source.report.get("ocr_whole_file"))


# ---------------------------------------------------------------- 入口


async def run_ocr_submit_stage(ctx: KnowledgeWorkerContext, document_id: uuid.UUID) -> None:
    """解析阶段、手动重试、巡检（还没有 ocr_jobs 时）投递它；每次进来都重新计时。"""

    async def work(claim: StageClaim) -> None:
        await _advance(ctx, claim, restart=True)

    await run_claimed_stage(ctx, document_id, DocumentStage.OCR, work)


async def run_ocr_poll_stage(ctx: KnowledgeWorkerContext, document_id: uuid.UUID) -> None:
    """OCR 阶段自己按轮询间隔投递；巡检在已有 ocr_jobs 时补投。"""

    async def work(claim: StageClaim) -> None:
        await _advance(ctx, claim, restart=False)

    await run_claimed_stage(ctx, document_id, DocumentStage.OCR, work)


async def _advance(ctx: KnowledgeWorkerContext, claim: StageClaim, *, restart: bool) -> None:
    source = await _load_source(ctx, claim)
    if source is None:
        return
    run = _Run(claim, source, await _read_local(ctx, claim))
    state = OcrJobs.load(source.ocr_jobs)
    if restart or state.started_at is None:
        state = state.restart(source.now)
    if state.uncovered(run.local.ocr_pages):
        await _submit_uncovered(ctx, run, state)
    else:
        await _poll_round(ctx, run, state)


async def _load_source(ctx: KnowledgeWorkerContext, claim: StageClaim) -> _Source | None:
    doc, kb = DocumentTable, KnowledgeBaseTable
    stmt = (
        select(
            doc.name,
            doc.storage_key,
            doc.uploaded_by,
            doc.ocr_jobs,
            doc.parse_report,
            kb.allow_external_parse,
            kb.ocr_model_or_route,
            func.now(),
        )
        .join(kb, kb.id == doc.kb_id)
        .where(doc.id == claim.document_id)
    )
    async with ctx.session_factory() as session:
        row = (await session.execute(stmt)).one_or_none()
    if row is None:
        return None
    name, storage_key, uploaded_by, ocr_jobs, report, external, route, now = row
    # 第 0 节：外发开关关着时只许内部部署的模型，云端供应商由网关拒绝
    residency = DataResidency.DOMESTIC if external else DataResidency.INTERNAL
    return _Source(
        name=name,
        storage_key=storage_key,
        uploaded_by=uploaded_by,
        route=route or ctx.settings.knowledge_ocr_default_route,
        residency=residency,
        ocr_jobs=ocr_jobs,
        report=dict(report or {}),
        now=now,
    )


async def _read_local(ctx: KnowledgeWorkerContext, claim: StageClaim) -> ParsedDocument:
    key = parsed_local_key(str(claim.document_id))
    raw = await read_object(ctx.storage, key, missing="本地解析结果不存在，请重新解析")
    try:
        local, _ = load_blocks(raw)
    except ValueError as exc:
        detail = "本地解析结果已损坏，请重新解析"
        raise StageFailure(DocumentErrorCode.PARSE_FAILED, detail) from exc
    return local


# ---------------------------------------------------------------- 收尾：失败、进入分块


async def _fail_run(
    ctx: KnowledgeWorkerContext,
    run: _Run,
    state: OcrJobs,
    *,
    code: DocumentErrorCode,
    detail: str,
) -> None:
    """和作废后的作业记录、已花的费用在同一个事务里失败。"""
    report = ocr_report(run.source.report, model=state.model_names(), cost_cny=state.cost_cny())
    async with ctx.session_factory() as session:
        saved = await save_state(session, ctx, run.claim, state, report=report)
        if saved and await fail_stage(session, run.claim, code, detail):
            await session.commit()
            logger.warning("文档 %s 在 OCR 阶段失败: %s", run.claim.document_id, code)


async def _to_chunk(
    ctx: KnowledgeWorkerContext,
    run: _Run,
    result: ParsedDocument,
    *,
    report: Mapping[str, Any],
    state: OcrJobs,
) -> None:
    """写 blocks.json、content.md（同解析阶段不走 OCR 时），凭租约推进，提交后投递。

    本地页上留下的 FIGURE 块还在时先进 figure 阶段，否则直接分块。
    """
    await write_object(
        ctx.storage,
        parsed_blocks_key(run.document_id),
        dump_blocks(result, report),
        content_type=JSON_CONTENT_TYPE,
    )
    await write_object(
        ctx.storage,
        parsed_markdown_key(run.document_id),
        render_markdown(result.blocks).encode("utf-8"),
        content_type=MARKDOWN_CONTENT_TYPE,
    )
    values = {"parse_report": dict(report), "ocr_jobs": state.dump()}
    stage, task = next_stage_after(result.blocks)
    async with ctx.session_factory() as session:
        if not await advance_stage(session, run.claim, stage, values=values):
            logger.info("文档 %s 的租约已失效，放弃 OCR 结果", run.claim.document_id)
            return
        await session.commit()
    logger.info("文档 %s OCR 完成，进入 %s 阶段", run.claim.document_id, stage)
    await send_task(ctx.queue, task, run.claim.document_id)


# ---------------------------------------------------------------- 提交


def _take(pieces: Iterator[JobPiece]) -> JobPiece | None:
    """在线程里取下一份：建子 PDF 是同步的 CPU 计算。"""
    try:
        return next(pieces, None)
    except OcrJobTooLargeError as exc:
        detail = f"第 {exc.page} 页超过 OCR 单个作业的大小上限"
        raise StageFailure(DocumentErrorCode.OCR_FAILED, detail) from exc
    except (ParseError, ValueError) as exc:
        logger.warning("拆分 OCR 作业失败", exc_info=True)
        raise StageFailure(DocumentErrorCode.OCR_FAILED, "无法拆分文件送 OCR") from exc


def _request(run: _Run, n: int, payload: bytes) -> DocumentParseJobRequest:
    attribution = knowledge_attribution(
        run.source.uploaded_by,
        kb_id=run.claim.kb_id,
        document_id=run.claim.document_id,
        purpose=UsagePurpose.OCR,
        residency=run.source.residency,
    )
    return DocumentParseJobRequest(
        model_or_route=run.source.route,
        file_bytes=payload,
        filename=f"{_JOB_FILE_STEM}-{n}{extension_of(run.source.name)}",
        attribution=attribution,
    )


async def _submit_pieces(
    ctx: KnowledgeWorkerContext, run: _Run, state: OcrJobs, pieces: Iterator[JobPiece]
) -> OcrJobs | None:
    """逐个提交，句柄一到手就落库；可重试的错误在有进展时停下，先轮询已送出的。

    返回 None 表示不用再轮询：租约已丢，或者被网关拒绝、已按第 4.4 节收尾。
    """
    progressed = False
    while (piece := await asyncio.to_thread(_take, pieces)) is not None:
        pages, payload = piece
        try:
            handle = await submit_job(ctx, _request(run, state.next_n, payload))
        except GatewayRejectedError as rejected:
            await _reject(ctx, run, state, rejected.code)
            return None
        except TransientStageError:
            if not progressed:
                raise
            logger.info("文档 %s 提交 OCR 遇到可重试错误，已送出的先轮询", run.document_id)
            break
        state = state.added(pages, handle)
        if not await commit_state(ctx, run.claim, state):
            return None
        progressed = True
    return state


async def _submit_uncovered(ctx: KnowledgeWorkerContext, run: _Run, state: OcrJobs) -> None:
    if not run.source.route:
        await _reject(ctx, run, state, NO_ROUTE_REASON)
        return
    data = await read_object(ctx.storage, run.source.storage_key, missing="原文件不存在")
    is_pdf = extension_of(run.source.name) == _PDF_EXTENSION
    build = piece_builder(data, is_pdf=is_pdf, page_count=run.local.page_count)
    groups = page_groups(
        state.uncovered(run.local.ocr_pages), ctx.settings.knowledge_ocr_pages_per_job
    )
    pieces = iter_job_pieces(groups, build, OCR_JOB_MAX_BYTES)
    submitted = await _submit_pieces(ctx, run, state, pieces)
    if submitted is not None:
        logger.info("文档 %s 已提交 %d 个 OCR 作业", run.document_id, len(submitted.jobs))
        await wait_and_poll(ctx, run.claim)


async def _reject(ctx: KnowledgeWorkerContext, run: _Run, state: OcrJobs, reason: str) -> None:
    """第 4.4 节：只有部分页送 OCR 且本地有文字时退回本地结果，否则 OCR_UNAVAILABLE。

    不整份送（whole_file 为 False）就是 auto 模式下 PDF 的部分页：local 模式从不进 OCR，
    ocr 模式的 PDF 和图片都整份送。按解析时的计划判断，不看之后改过的知识库模式。
    """
    if run.whole_file or not has_text(run.local):
        detail = f"OCR 不可用（{reason}）：知识库不允许外发解析，或 OCR 路由下没有可用的模型"
        raise StageFailure(DocumentErrorCode.OCR_UNAVAILABLE, detail)
    result = fallback_document(run.local, reason)
    report = fallback_report(run.source.report, result.warnings, cost_cny=state.cost_cny())
    logger.info("文档 %s 的 OCR 被拒绝（%s），退回本地解析结果", run.document_id, reason)
    await _to_chunk(ctx, run, result, report=report, state=state)


# ---------------------------------------------------------------- 轮询


async def _store_result(
    ctx: KnowledgeWorkerContext, run: _Run, job: OcrJob, result: DocumentParseJobResult
) -> None:
    """归一化结果写进 ocr/{n}.json：blocks.json 同一格式，页码已换成原文页码；版面里的图片区域
    另记一项，合并时裁图用。"""
    output = job_output(job.pages, result.blocks)
    report = {"model": result.handle.model_name, "cost_cny": result.handle.cost_cny}
    key = parsed_ocr_key(run.document_id, job.n)
    raw = dump_job_output(output, job.pages, report)
    await write_object(ctx.storage, key, raw, content_type=JSON_CONTENT_TYPE)


async def _poll_one(
    ctx: KnowledgeWorkerContext, run: _Run, state: OcrJobs, job: OcrJob
) -> OcrJobs | None:
    """查一次并写回句柄。失败的作业不在这里写回，由调用方和失败一起写；None 表示租约已丢。"""
    result = await poll_job(ctx, job.handle)
    updated = state.updated(job.n, result.handle)
    if result.handle.status is AsyncJobStatus.FAILED:
        return updated
    if result.handle.status is AsyncJobStatus.SUCCEEDED:
        # 先写结果再落库：库里记成功的作业，结果一定已经在对象存储里
        await _store_result(ctx, run, job, result)
    if not await commit_state(ctx, run.claim, updated):
        return None
    return updated


async def _poll_unfinished(
    ctx: KnowledgeWorkerContext, run: _Run, state: OcrJobs
) -> OcrJobs | None:
    """返回 None 表示已经收尾或租约已丢。

    查询报了不可重试的错（模型被删、作业号无效等）：这个作业再也查不出结果，和作业失败一样作废它，
    重试时重新提交那几页。
    """
    progressed = False
    for job in state.unfinished():
        try:
            polled = await _poll_one(ctx, run, state, job)
        except TransientStageError:
            if not progressed:
                raise
            logger.info("文档 %s 查询 OCR 遇到可重试错误，剩下的下一轮再查", run.document_id)
            break
        except StageFailure as failure:
            dropped = state.dropped(job.n)
            await _fail_run(ctx, run, dropped, code=failure.code, detail=failure.detail)
            return None
        if polled is None:
            return None
        state, progressed = polled, True
        if state.first_failed() is not None:
            break
    return state


async def _poll_round(ctx: KnowledgeWorkerContext, run: _Run, state: OcrJobs) -> None:
    polled = await _poll_unfinished(ctx, run, state)
    if polled is None:
        return
    failed = polled.first_failed()
    timeout = ctx.settings.knowledge_ocr_timeout_seconds
    if failed is not None:
        code = failed.handle.error_code or "UNKNOWN"
        await _fail_run(
            ctx,
            run,
            polled.without_failed(),
            code=DocumentErrorCode.OCR_FAILED,
            detail=f"OCR 作业失败（{code}）",
        )
    elif polled.all_succeeded(run.local.ocr_pages):
        await _finish(ctx, run, polled)
    elif is_timed_out(polled.started_at, run.source.now, timeout):
        await _fail_run(
            ctx,
            run,
            polled.only_succeeded(),
            code=DocumentErrorCode.OCR_TIMEOUT,
            detail=f"OCR 超过 {timeout} 秒仍未完成",
        )
    else:
        await wait_and_poll(ctx, run.claim)


# ---------------------------------------------------------------- 合并


def _decode_result(raw: bytes) -> JobOutput:
    try:
        return load_job_output(raw)
    except ValueError as exc:
        raise StageFailure(DocumentErrorCode.OCR_FAILED, "OCR 结果已损坏，请重新解析") from exc


async def _finish(ctx: KnowledgeWorkerContext, run: _Run, state: OcrJobs) -> None:
    """各作业的结果一起读回来（不逐个等），和 local.json 按页合并；图片见 ocr_figures.py。"""
    keys = [parsed_ocr_key(run.document_id, job.n) for job in state.ordered()]
    missing = "OCR 结果不存在，请重新解析"
    raws = await asyncio.gather(*(read_object(ctx.storage, key, missing=missing) for key in keys))
    outputs = [_decode_result(raw) for raw in raws]
    report = ocr_report(run.source.report, model=state.model_names(), cost_cny=state.cost_cny())
    source = run.source
    figures = OcrFigureSource(
        run.claim.document_id, source.name, source.storage_key, run.whole_file
    )
    merged, report = await merge_with_figures(ctx, figures, run.local, outputs, report=report)
    await _to_chunk(ctx, run, merged, report=report, state=state)
