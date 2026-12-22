"""解析阶段（docs/design/knowledge-v1.md 第 4.4、4.6、6.3 节）。

下载原文件 → 核对大小和 sha256 → 按扩展名选插件、用魔数核对 → 解析 → 解析计划：
- 需要 OCR：写 local.json，进入 ocr 阶段，投递 ocr_submit_document；
- 不需要：写 blocks.json 和 content.md；有 FIGURE 块时进入 figure 阶段、投递 describe_figures，
  否则进入 chunk 阶段、投递 chunk_document。

知识库开了图片理解（且允许外发）时，插件按 figure_max_per_document 留下要识别的图，这里处理好
存进对象存储，并在原位置放 FIGURE 块（knowledge-figures-v1.md 第 1、3.3 节）。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from sqlalchemy import select

from app.core.config import Settings
from app.core.storage import parsed_blocks_key, parsed_local_key, parsed_markdown_key
from app.core.utils import sha256_hex
from app.knowledge import task_names
from app.knowledge.enums import DocumentStage, FigureMode, ParseMode
from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.figure_store import next_stage_after, store_figures
from app.knowledge.ingest.parsing import (
    ParsedDocument,
    ParseDecision,
    ParseError,
    ParseLimits,
    ParserPlugin,
    decide,
    dump_blocks,
    extension_of,
    is_image,
    render_markdown,
    resolve_plugin,
)
from app.knowledge.ingest.parsing.figures import (
    NOT_DESCRIBED_WARNING,
    figure_report,
    figure_warnings,
    insert_figure_blocks,
)
from app.knowledge.ingest.stages import (
    StageClaim,
    StageFailure,
    advance_stage,
    read_object,
    run_claimed_stage,
    send_task,
    write_object,
)
from app.knowledge.runtime import KnowledgeWorkerContext
from app.knowledge.tables import DocumentTable, KnowledgeBaseTable
from app.knowledge.text import ANALYZER_VERSION

__all__ = ["build_parse_report", "run_parse_stage", "with_figure_warnings"]

logger = logging.getLogger(__name__)

JSON_CONTENT_TYPE = "application/json"
MARKDOWN_CONTENT_TYPE = "text/markdown; charset=utf-8"
_PDF_EXTENSION = ".pdf"

_PARSE_DETAILS: Mapping[DocumentErrorCode, str] = {
    DocumentErrorCode.TOO_MANY_PAGES: "页数超过上限",
    DocumentErrorCode.TEXT_TOO_LONG: "文字超过上限",
    DocumentErrorCode.ARCHIVE_BOMB: "文件解压后过大或条目过多",
    DocumentErrorCode.ENCRYPTED_FILE: "文件有密码保护",
    DocumentErrorCode.UNSUPPORTED_FILE_TYPE: "不支持这种文件类型",
    DocumentErrorCode.PARSE_FAILED: "文件解析失败",
}
_DECISION_DETAILS: Mapping[DocumentErrorCode, str] = {
    DocumentErrorCode.OCR_REQUIRED: "文件里没有可提取的文字，知识库设置为不调用 OCR",
    DocumentErrorCode.OCR_UNAVAILABLE: "需要 OCR，但没有配置 OCR 模型",
}


@dataclass(frozen=True, slots=True)
class _Source:
    name: str
    storage_key: str
    size_bytes: int
    sha256: str
    parse_mode: ParseMode
    ocr_route: str | None
    figure_keep: int  # 开了图片理解且允许外发时为 figure_max_per_document，否则 0


async def run_parse_stage(ctx: KnowledgeWorkerContext, document_id: uuid.UUID) -> None:
    async def work(claim: StageClaim) -> None:
        await _parse(ctx, claim)

    await run_claimed_stage(ctx, document_id, DocumentStage.PARSE, work)


async def _load_source(ctx: KnowledgeWorkerContext, claim: StageClaim) -> _Source | None:
    doc, kb = DocumentTable, KnowledgeBaseTable
    stmt = (
        select(
            doc.name,
            doc.storage_key,
            doc.size_bytes,
            doc.sha256,
            kb.parse_mode,
            kb.ocr_model_or_route,
            kb.figure_mode,
            kb.allow_external_parse,
            kb.figure_max_per_document,
        )
        .join(kb, kb.id == doc.kb_id)
        .where(doc.id == claim.document_id)
    )
    async with ctx.session_factory() as session:
        row = (await session.execute(stmt)).one_or_none()
    if row is None:
        return None
    (
        name,
        storage_key,
        size_bytes,
        sha256,
        parse_mode,
        ocr_route,
        figure_mode,
        external,
        figure_max,
    ) = row
    describing = figure_mode == FigureMode.DESCRIBE.value and external
    return _Source(
        name=name,
        storage_key=storage_key,
        size_bytes=size_bytes,
        sha256=sha256,
        parse_mode=ParseMode(parse_mode),
        ocr_route=ocr_route,
        figure_keep=figure_max if describing else 0,
    )


def _verify(data: bytes, source: _Source) -> None:
    """上传时客户端声明的大小和 sha256 都要对得上，不一致就是 CHECKSUM_MISMATCH。"""
    if len(data) != source.size_bytes:
        raise StageFailure(DocumentErrorCode.CHECKSUM_MISMATCH, "文件大小和上传时声明的不一致")
    if sha256_hex(data) != source.sha256.strip().lower():
        raise StageFailure(
            DocumentErrorCode.CHECKSUM_MISMATCH, "文件内容和上传时声明的校验和不一致"
        )


def _parse_failure(exc: ParseError) -> StageFailure:
    return StageFailure(exc.code, exc.detail or _PARSE_DETAILS.get(exc.code, "文件解析失败"))


def _resolve(name: str, data: bytes) -> ParserPlugin:
    try:
        return resolve_plugin(name, data)
    except ParseError as exc:
        raise _parse_failure(exc) from exc


def _run_plugin(
    plugin: ParserPlugin, data: bytes, name: str, limits: ParseLimits
) -> ParsedDocument:
    """在线程里跑：插件是同步的 CPU 计算。库内异常的原文只进日志，不进 error_detail。"""
    try:
        return plugin.parse(data, filename=name, limits=limits)
    except ParseError as exc:
        raise _parse_failure(exc) from exc
    except Exception as exc:
        logger.warning("解析插件 %s 出错", plugin.name, exc_info=True)
        raise StageFailure(DocumentErrorCode.PARSE_FAILED, "文件解析失败") from exc


def _page_numbers(parsed: ParsedDocument, decision: ParseDecision) -> tuple[int | None, int, int]:
    """(总页数, 本地解析的页数, 送 OCR 的页数)；没有页概念的格式总页数和本地页数为 None。"""
    total = parsed.page_count
    if decision.whole_file:
        return total, 0, total or 1
    ocr = len(decision.ocr_pages)
    if total is None:
        return None, 0, ocr
    skipped = 0 if decision.ocr_pages else len(parsed.ocr_pages)
    return total, max(total - ocr - skipped, 0), ocr


def build_parse_report(
    plugin_name: str, parsed: ParsedDocument, decision: ParseDecision
) -> dict[str, Any]:
    """第 4.6 节的 parse_report。ocr_model、ocr_cost_cny 由 OCR 阶段（K5）填写。

    插件统计了图片时多一项 figures（knowledge-figures-v1.md 第 8.1 节）。
    """
    total, local, ocr = _page_numbers(parsed, decision)
    report: dict[str, Any] = {
        "plugin": plugin_name,
        "pages_total": total,
        "pages_local": local if total is not None else None,
        "pages_ocr": ocr,
        "ocr_whole_file": decision.whole_file,
        "ocr_model": None,
        "ocr_cost_cny": 0.0,
        "warnings": list(decision.warnings),
        "analyzer_version": ANALYZER_VERSION,
    }
    if parsed.figures is not None:
        report["figures"] = figure_report(parsed.figures)
    return report


def with_figure_warnings(parsed: ParsedDocument, *, describing: bool = False) -> ParsedDocument:
    """图片告警并进 parsed.warnings：解析计划、OCR 合并、OCR 退回本地都沿用它，不会丢。

    describing：有图交给 figure 阶段识别时，「未识别」由那个阶段按结果算，这里不加。
    """
    warnings = figure_warnings(parsed.figures or ())
    if describing:
        warnings = tuple(code for code in warnings if not code.startswith(NOT_DESCRIBED_WARNING))
    return replace(parsed, warnings=(*parsed.warnings, *warnings)) if warnings else parsed


def _decide(source: _Source, parsed: ParsedDocument, settings: Settings) -> ParseDecision:
    decision = decide(
        mode=source.parse_mode,
        parsed=parsed,
        ocr_available=bool(source.ocr_route or settings.knowledge_ocr_default_route),
        is_image=is_image(source.name),
        is_pdf=extension_of(source.name) == _PDF_EXTENSION,
    )
    if decision.error_code is not None:
        raise StageFailure(decision.error_code, _DECISION_DETAILS.get(decision.error_code, ""))
    return decision


async def _with_figures(
    ctx: KnowledgeWorkerContext, claim: StageClaim, source: _Source, parsed: ParsedDocument
) -> tuple[ParsedDocument, ParseDecision]:
    """先按解析计划存图（送 OCR 的页上的图不存），再加告警、重算计划，最后放 FIGURE 块。

    计划要在放 FIGURE 块之前算：FIGURE 块没有文字，不能让「有没有块」的判断变样。
    """
    planned = _decide(source, parsed, ctx.settings)
    stored = await store_figures(ctx, str(claim.document_id), parsed, planned)
    parsed = with_figure_warnings(parsed, describing=bool(stored))
    decision = _decide(source, parsed, ctx.settings)
    if stored:
        blocks = insert_figure_blocks(parsed.blocks, parsed.figures or (), stored)
        parsed = replace(parsed, blocks=blocks)
    return parsed, decision


async def _parse(ctx: KnowledgeWorkerContext, claim: StageClaim) -> None:
    source = await _load_source(ctx, claim)
    if source is None:
        return
    data = await read_object(ctx.storage, source.storage_key, missing="原文件不存在")
    _verify(data, source)
    plugin = _resolve(source.name, data)
    limits = ParseLimits.from_settings(ctx.settings, figure_keep=source.figure_keep)
    parsed = await asyncio.to_thread(_run_plugin, plugin, data, source.name, limits)
    parsed, decision = await _with_figures(ctx, claim, source, parsed)
    report = build_parse_report(plugin.name, parsed, decision)
    if decision.needs_ocr:
        await _to_ocr(ctx, claim, parsed, decision=decision, report=report)
    else:
        await _to_chunk(ctx, claim, parsed, decision=decision, report=report)


async def _advance(
    ctx: KnowledgeWorkerContext,
    claim: StageClaim,
    stage: DocumentStage,
    values: Mapping[str, Any],
) -> bool:
    async with ctx.session_factory() as session:
        if not await advance_stage(session, claim, stage, values=values):
            logger.info("文档 %s 的租约已失效，放弃解析结果", claim.document_id)
            return False
        await session.commit()
    return True


def _stage_values(parsed: ParsedDocument, report: Mapping[str, Any]) -> dict[str, Any]:
    """重新解析时作废上一轮的 OCR 作业：页的划分可能变了，OCR 阶段从头提交。"""
    return {"page_count": parsed.page_count, "parse_report": dict(report), "ocr_jobs": None}


async def _to_ocr(
    ctx: KnowledgeWorkerContext,
    claim: StageClaim,
    parsed: ParsedDocument,
    *,
    decision: ParseDecision,
    report: Mapping[str, Any],
) -> None:
    """local.json 的 ocr_pages 是要送 OCR 的页（整份送时为全部页），整份与否见 ocr_whole_file。"""
    pages = decision.ocr_pages or tuple(range(1, (parsed.page_count or 1) + 1))
    local = ParsedDocument(
        parsed.blocks,
        parsed.page_count,
        pages,
        decision.warnings,
        page_titles=parsed.page_titles,
    )
    key = parsed_local_key(str(claim.document_id))
    await write_object(ctx.storage, key, dump_blocks(local, report), content_type=JSON_CONTENT_TYPE)
    if await _advance(ctx, claim, DocumentStage.OCR, _stage_values(parsed, report)):
        logger.info("文档 %s 解析完成，进入 OCR 阶段", claim.document_id)
        await send_task(ctx.queue, task_names.OCR_SUBMIT_DOCUMENT, claim.document_id)


async def _to_chunk(
    ctx: KnowledgeWorkerContext,
    claim: StageClaim,
    parsed: ParsedDocument,
    *,
    decision: ParseDecision,
    report: Mapping[str, Any],
) -> None:
    result = ParsedDocument(parsed.blocks, parsed.page_count, parsed.ocr_pages, decision.warnings)
    document_id = str(claim.document_id)
    await write_object(
        ctx.storage,
        parsed_blocks_key(document_id),
        dump_blocks(result, report),
        content_type=JSON_CONTENT_TYPE,
    )
    await write_object(
        ctx.storage,
        parsed_markdown_key(document_id),
        render_markdown(parsed.blocks).encode("utf-8"),
        content_type=MARKDOWN_CONTENT_TYPE,
    )
    stage, task = next_stage_after(parsed.blocks)
    if await _advance(ctx, claim, stage, _stage_values(parsed, report)):
        logger.info("文档 %s 解析完成，进入 %s 阶段", claim.document_id, stage)
        await send_task(ctx.queue, task, claim.document_id)
