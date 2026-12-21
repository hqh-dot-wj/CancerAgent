"""OCR 合并时的图片（docs/design/knowledge-figures-v1.md 第 3.1 节 F4）。

全部作业完成、和 local.json 按页合并时调用 merge_with_figures。知识库开了图片理解且允许外发
（规则同 parse_stage._load_source，按合并时的设置）时：

- PDF：OCR 页上有区域的 IMAGE（ocr/{n}.json 里记的 FigureRegion）从原文件对应页裁下来，
  和本地图同一套判断（figures/crops.py）；没有区域的记 broken。FIGURE 块放在版面顺序的原位置，
  页码是原文页码。
- 单张图片文件（整份送 OCR）：整张图作为第 1 页开头的一个 FIGURE 块，OCR 出的文字跟在后面；
  版面里的图片区域不另裁，避免重复。
- 上限：本地页已存的图 + 这里新存的图，不同的图合计不超过 figure_max_per_document；超出的
  不存、不放块，仍计入「有内容」。
- 统计：OCR 页上的图并进 parse_report.figures。部分页送 OCR 时本地统计只含本地页（扫描页不在
  本地登记），两边相加；整份送 OCR 时本地统计的图都在被替换的页上，改用 OCR 这边的统计。
  两条图片告警按现有规则重算，块里有 FIGURE 时「未识别」留给 figure 阶段按结果算。

原文件只在要裁图或整张识别时下载一次；渲染、裁剪、处理图片都在线程里，存图并发写。
没开图片理解时和以前完全一样：IMAGE 丢掉，统计和告警不动。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from sqlalchemy import select

from app.knowledge.enums import FigureMode
from app.knowledge.ingest.figure_store import save_figures
from app.knowledge.ingest.figures.crops import (
    Collected,
    FigureRegion,
    collect_crops,
    whole_image,
)
from app.knowledge.ingest.ocr_merge import JobOutput, merge_pages
from app.knowledge.ingest.parsing import Block, BlockKind, ParsedDocument, ParseLimits, extension_of
from app.knowledge.ingest.parsing.figures import (
    add_figure_stats,
    insert_figure_blocks,
    refresh_figure_warnings,
)
from app.knowledge.ingest.parsing.ir import FigureNote
from app.knowledge.ingest.stages import read_object
from app.knowledge.runtime import KnowledgeWorkerContext
from app.knowledge.tables import DocumentTable, KnowledgeBaseTable

__all__ = ["OcrFigureSource", "merge_with_figures"]

_PDF_EXTENSION = ".pdf"


@dataclass(frozen=True, slots=True)
class OcrFigureSource:
    document_id: uuid.UUID
    name: str  # 原文件名：按扩展名区分 PDF 和图片
    storage_key: str  # 原文件
    whole_file: bool  # 整份送 OCR（ocr 模式的 PDF、图片）

    @property
    def is_pdf(self) -> bool:
        return extension_of(self.name) == _PDF_EXTENSION


async def merge_with_figures(
    ctx: KnowledgeWorkerContext,
    source: OcrFigureSource,
    local: ParsedDocument,
    outputs: Sequence[JobOutput],
    *,
    report: Mapping[str, Any],
) -> tuple[ParsedDocument, dict[str, Any]]:
    """outputs 按 OcrJobs.ordered() 的顺序；返回合并后的文档和更新过的 parse_report。"""
    blocks, regions = _flatten(outputs)
    limit = await _describe_limit(ctx, source.document_id)
    if limit <= 0:
        return merge_pages(local, blocks), dict(report)
    budget = max(limit - len(_local_figures(local)), 0)
    limits = ParseLimits.from_settings(ctx.settings, figure_keep=budget)
    notes, images = await _collect(ctx, source, regions, limits)
    stored = await save_figures(ctx, str(source.document_id), images)
    merged = merge_pages(local, insert_figure_blocks(blocks, notes, stored))
    return _with_stats(merged, report, notes, whole_file=source.whole_file)


async def _describe_limit(ctx: KnowledgeWorkerContext, document_id: uuid.UUID) -> int:
    """开了图片理解且允许外发时为 figure_max_per_document，否则 0。"""
    doc, kb = DocumentTable, KnowledgeBaseTable
    stmt = (
        select(kb.figure_mode, kb.allow_external_parse, kb.figure_max_per_document)
        .join(doc, doc.kb_id == kb.id)
        .where(doc.id == document_id)
    )
    async with ctx.session_factory() as session:
        row = (await session.execute(stmt)).one_or_none()
    if row is None:
        return 0
    mode, external, limit = row
    return int(limit) if mode == FigureMode.DESCRIBE.value and external else 0


def _flatten(outputs: Sequence[JobOutput]) -> tuple[list[Block], list[FigureRegion]]:
    """各作业的块接起来，图片区域的位置换成接起来之后的块序号。"""
    blocks: list[Block] = []
    regions: list[FigureRegion] = []
    for output in outputs:
        offset = len(blocks)
        regions += [replace(region, position=region.position + offset) for region in output.regions]
        blocks += output.blocks
    return blocks, regions


def _local_figures(local: ParsedDocument) -> set[str]:
    """本地页上已存的图：解析阶段只为本地页存图、放 FIGURE 块。"""
    replaced = frozenset(local.ocr_pages)
    return {
        block.figure
        for block in local.blocks
        if block.kind is BlockKind.FIGURE and block.figure and block.page not in replaced
    }


async def _collect(
    ctx: KnowledgeWorkerContext,
    source: OcrFigureSource,
    regions: Sequence[FigureRegion],
    limits: ParseLimits,
) -> Collected:
    """PDF 裁区域；单张图片文件（整份送 OCR）整张登记；原文件只在用得上时下载。"""
    if not source.is_pdf and not source.whole_file:
        return (), {}
    needs_file = not source.is_pdf or any(region.box is not None for region in regions)
    data = b""
    if needs_file:
        data = await read_object(ctx.storage, source.storage_key, missing="原文件不存在")
    if source.is_pdf:
        return await asyncio.to_thread(collect_crops, data, regions, limits)
    return await asyncio.to_thread(whole_image, data, limits)


def _with_stats(
    merged: ParsedDocument,
    report: Mapping[str, Any],
    notes: Sequence[FigureNote],
    *,
    whole_file: bool,
) -> tuple[ParsedDocument, dict[str, Any]]:
    stats = add_figure_stats(None if whole_file else report.get("figures"), notes)
    describing = any(block.kind is BlockKind.FIGURE for block in merged.blocks)
    warnings = refresh_figure_warnings(merged.warnings, stats, describing=describing)
    reported = list(report.get("warnings") or ())
    reported_warnings = refresh_figure_warnings(reported, stats, describing=describing)
    updated = {**report, "figures": stats, "warnings": list(reported_warnings)}
    return replace(merged, warnings=warnings), updated
