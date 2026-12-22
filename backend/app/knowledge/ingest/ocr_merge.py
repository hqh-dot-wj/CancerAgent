"""OCR 的拆作业、结果归一与按页合并（docs/design/knowledge-v1.md 第 4.4、4.5、4.6 节）。

纯函数，不碰数据库、对象存储和网络；I/O 在 ocr_stage.py。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from types import MappingProxyType
from typing import Any

from app.knowledge.ingest.figures.crops import FigureRegion, dump_regions, load_regions
from app.knowledge.ingest.parsing import Block, BlockKind, ParsedDocument, dump_blocks, load_blocks
from app.knowledge.ingest.parsing.ir import MAX_HEADING_LEVEL
from app.knowledge.ingest.parsing.planner import skipped_pages_warning
from app.knowledge.ingest.parsing.plugins import pdf
from app.knowledge.ingest.parsing.slides import is_ordinal_heading
from app.model_hub.domain import LayoutKind, ParsedLayoutBlock

__all__ = [
    "OCR_JOB_MAX_BYTES",
    "REGIONS_KEY",
    "REJECTED_WARNING",
    "JobOutput",
    "JobPiece",
    "OcrJobTooLargeError",
    "dump_job_output",
    "fallback_document",
    "fallback_report",
    "fit_job",
    "has_text",
    "is_timed_out",
    "iter_job_pieces",
    "job_blocks",
    "job_output",
    "load_job_output",
    "merge_pages",
    "ocr_report",
    "page_groups",
    "piece_builder",
    "rejected_warning",
]

# 单个作业的原始字节上限：base64 之后约 40 MiB，低于网关 50 MiB 的上限，留出表单开销
OCR_JOB_MAX_BYTES = 30 * 1024 * 1024
REJECTED_WARNING = "ocr_rejected"
REGIONS_KEY = "figure_regions"  # ocr/{n}.json 的 report 里记图片区域的键

type JobPiece = tuple[tuple[int, ...], bytes]
type PieceBuilder = Callable[[tuple[int, ...]], bytes]

# HEADER、FOOTER、OTHER、IMAGE 不在表里：页眉页脚、页码、印章、图片本身都不成文字块；
# 图片的位置另记成 FigureRegion，开了图片理解时合并阶段按它裁图（ocr_figures.py）
_KINDS: Mapping[LayoutKind, BlockKind] = MappingProxyType(
    {
        LayoutKind.TITLE: BlockKind.HEADING,
        LayoutKind.TEXT: BlockKind.PARAGRAPH,
        LayoutKind.TABLE: BlockKind.TABLE,
        LayoutKind.FORMULA: BlockKind.FORMULA,
        LayoutKind.CODE: BlockKind.CODE,
        LayoutKind.CAPTION: BlockKind.CAPTION,
    }
)


class OcrJobTooLargeError(Exception):
    """单页（或整张图片）就超过了作业的字节上限，没法再拆。"""

    def __init__(self, page: int) -> None:
        super().__init__(page)
        self.page = page


# ---------------------------------------------------------------- 拆作业


def page_groups(pages: Iterable[int], max_pages: int) -> list[tuple[int, ...]]:
    """去重、升序后按页数上限切组；组内页序就是子文件的页序。"""
    ordered = sorted(set(pages))
    starts = range(0, len(ordered), max_pages)
    return [tuple(ordered[start : start + max_pages]) for start in starts]


def fit_job(pages: tuple[int, ...], build: PieceBuilder, max_bytes: int) -> list[JobPiece]:
    """build 出这组页的文件；超过字节上限就对半拆开各自重建，直到放得下。

    子 PDF 的大小不是各页之和（字体等资源会在每份里各存一份），只能建出来再量。
    """
    data = build(pages)
    if len(data) <= max_bytes:
        return [(pages, data)]
    del data  # 超限的那份不留在内存里，拆开后重建
    if len(pages) == 1:
        raise OcrJobTooLargeError(pages[0])
    middle = len(pages) // 2
    return [*fit_job(pages[:middle], build, max_bytes), *fit_job(pages[middle:], build, max_bytes)]


def iter_job_pieces(
    groups: Iterable[tuple[int, ...]], build: PieceBuilder, max_bytes: int
) -> Iterator[JobPiece]:
    """逐组生成：内存里最多只有一组的子文件，几千页的大文件也不会一次全建出来。"""
    for group in groups:
        yield from fit_job(group, build, max_bytes)


def piece_builder(data: bytes, *, is_pdf: bool, page_count: int | None) -> PieceBuilder:
    """图片只能整张送；PDF 要的正好是全部页时直接送原文件，其余按页抽成子 PDF。"""
    if not is_pdf:
        return lambda _pages: data
    everything = tuple(range(1, (page_count or 0) + 1))

    def build(pages: tuple[int, ...]) -> bytes:
        return data if pages == everything else pdf.build_sub_pdf(data, pages)

    return build


# ---------------------------------------------------------------- 结果归一与合并


def _to_block(item: ParsedLayoutBlock, page: int) -> Block | None:
    kind = _KINDS.get(item.kind)
    text = item.text.strip()
    if kind is None or not text:
        return None
    level = min(max(item.level, 1), MAX_HEADING_LEVEL) if kind is BlockKind.HEADING else 0
    return Block(kind, text, level, page)


@dataclass(frozen=True, slots=True)
class JobOutput:
    """一个 OCR 作业归一后的结果：块的页码已换成原文页码；regions 是版面里的图片，位置按本作业
    的块序号记，合并时裁图用（ingest/ocr_figures.py）。"""

    blocks: tuple[Block, ...]
    regions: tuple[FigureRegion, ...] = ()


def job_output(pages: Sequence[int], layout: Iterable[ParsedLayoutBlock]) -> JobOutput:
    """作业内页序号换成原文页码。上游给出越界的页序号时就近归到首页或末页，不丢文字。

    IMAGE 本身不成块，只记下它在第几个块之前、在哪一页、区域在哪。
    """
    if not pages:
        return JobOutput(())
    last = len(pages) - 1
    blocks: list[Block] = []
    regions: list[FigureRegion] = []
    for item in layout:
        page = pages[min(max(item.page_index, 0), last)]
        if item.kind is LayoutKind.IMAGE:
            regions.append(FigureRegion(len(blocks), page, item.region))
        block = _to_block(item, page)
        if block is not None:
            blocks.append(block)
    return JobOutput(tuple(blocks), tuple(regions))


def job_blocks(pages: Sequence[int], layout: Iterable[ParsedLayoutBlock]) -> tuple[Block, ...]:
    return job_output(pages, layout).blocks


def dump_job_output(output: JobOutput, pages: Sequence[int], report: Mapping[str, Any]) -> bytes:
    """ocr/{n}.json：blocks.json 同一格式；有图片区域时 report 里多一项 REGIONS_KEY。"""
    doc = ParsedDocument(output.blocks, len(pages), tuple(pages))
    regions = {REGIONS_KEY: dump_regions(output.regions)} if output.regions else {}
    return dump_blocks(doc, {**report, **regions})


def load_job_output(raw: bytes) -> JobOutput:
    """读 ocr/{n}.json；F4 之前写的结果没有图片区域。格式不对时抛 ValueError。"""
    doc, report = load_blocks(raw)
    return JobOutput(doc.blocks, load_regions(report.get(REGIONS_KEY)))


def _page_key(block: Block) -> int:
    return block.page or 0


def merge_pages(local: ParsedDocument, ocr_blocks: Iterable[Block]) -> ParsedDocument:
    """送了 OCR 的页（local.ocr_pages）用 OCR 结果，其余页用本地结果，按原文页序排列。

    排序是稳定的：同一页里本地块、OCR 块各自保持原来的先后。幻灯片式 PDF 的 OCR 页先按页提标题。
    """
    replaced = frozenset(local.ocr_pages)
    kept = [block for block in local.blocks if block.page not in replaced]
    ocr = _lift_page_headings(ocr_blocks) if local.page_titles else list(ocr_blocks)
    blocks = sorted([*kept, *ocr], key=_page_key)
    return ParsedDocument(tuple(blocks), local.page_count, local.ocr_pages, local.warnings)


def _lift_page_headings(blocks: Iterable[Block]) -> list[Block]:
    """OCR 页上的标题按页整体上提，这一页最高的标题成 1 级，和本地页的页标题同级。

    OCR 的层级是整份作业一起排的：封面的标题是 1 级，章节扉页、内容页的标题从 2 级起，不提的话
    扉页的标题会挂在上一页（本地解析）的页标题下面。只有序号的标题（「01」）分段时不算，这里也不算。
    """
    items = list(blocks)
    tops: dict[int | None, int] = {}
    for block in items:
        if block.kind is BlockKind.HEADING and not is_ordinal_heading(block.text):
            level = max(block.level, 1)
            tops[block.page] = min(tops.get(block.page, level), level)
    return [_lifted(block, tops.get(block.page, 1)) for block in items]


def _lifted(block: Block, top: int) -> Block:
    if block.kind is not BlockKind.HEADING or top <= 1:
        return block
    return replace(block, level=max(block.level - top + 1, 1))


def has_text(doc: ParsedDocument) -> bool:
    return any(block.text.strip() for block in doc.blocks)


def rejected_warning(reason: str) -> str:
    return f"{REJECTED_WARNING}:{reason}"


def fallback_document(local: ParsedDocument, reason: str) -> ParsedDocument:
    """OCR 被网关拒绝时退回本地结果：要 OCR 的页跳过，并记下被拒的原因码。"""
    warnings = (*local.warnings, skipped_pages_warning(local.ocr_pages), rejected_warning(reason))
    return ParsedDocument(local.blocks, local.page_count, local.ocr_pages, warnings)


def is_timed_out(started_at: datetime | None, now: datetime, timeout_seconds: float) -> bool:
    if started_at is None:
        return False
    return (now - started_at).total_seconds() > timeout_seconds


# ---------------------------------------------------------------- parse_report（第 4.6 节）


def ocr_report(report: Mapping[str, Any], *, model: str | None, cost_cny: float) -> dict[str, Any]:
    return {**report, "ocr_model": model, "ocr_cost_cny": cost_cny}


def fallback_report(
    report: Mapping[str, Any], warnings: Sequence[str], *, cost_cny: float
) -> dict[str, Any]:
    """退回本地：没有页经过 OCR；已经花掉的费用照记。"""
    return {
        **report,
        "pages_ocr": 0,
        "ocr_model": None,
        "ocr_cost_cny": cost_cny,
        "warnings": list(warnings),
    }
