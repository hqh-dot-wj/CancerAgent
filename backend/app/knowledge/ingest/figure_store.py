"""解析、OCR 阶段与图片理解的衔接（docs/design/knowledge-figures-v1.md 第 1、3.3 节）。

- store_figures：解析阶段把要识别的图处理好（缩放、去元数据、转 PNG/JPEG），存进
  parsed/{doc}/figures/{sha256}；送 OCR 的页上的图不存，那些页的块会被 OCR 结果替换；
- save_figures：处理并存图的公共部分，OCR 合并时存裁出来的图也用它（ingest/ocr_figures.py）；
- next_stage_after：块序列里有 FIGURE 块就先进 figure 阶段，否则直接分块。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Collection, Iterable, Mapping
from typing import Final

from app.core.storage import parsed_figure_key
from app.core.utils import gather_bounded
from app.knowledge import task_names
from app.knowledge.enums import DocumentStage
from app.knowledge.ingest.figures.images import NormalizedImage, normalize_image
from app.knowledge.ingest.parsing import Block, BlockKind, ParsedDocument
from app.knowledge.ingest.parsing.ir import FigureNote
from app.knowledge.ingest.parsing.planner import ParseDecision
from app.knowledge.ingest.stages import write_object
from app.knowledge.runtime import KnowledgeWorkerContext

__all__ = ["next_stage_after", "save_figures", "store_figures", "wanted_figures"]

logger = logging.getLogger(__name__)

STORE_CONCURRENCY: Final = 8


def wanted_figures(
    notes: Iterable[FigureNote], images: Collection[str], ocr_pages: Collection[int]
) -> list[str]:
    """要存的图：有内容、留了字节、至少有一处不在送 OCR 的页上；按文档顺序去重。"""
    wanted: dict[str, None] = {}
    for note in notes:
        digest = note.digest
        if digest is None or note.skip is not None or note.page in ocr_pages:
            continue
        if digest in images:
            wanted.setdefault(digest, None)
    return list(wanted)


def _normalize_all(images: Mapping[str, bytes], max_pixels: int) -> dict[str, NormalizedImage]:
    """CPU 活，在线程里跑；处理不了的图（解不开、超像素）跳过，原处的 FIGURE 块也不放。"""
    result: dict[str, NormalizedImage] = {}
    for digest, data in images.items():
        normalized = _normalize_one(data, max_pixels)
        if normalized is not None:
            result[digest] = normalized
    return result


def _normalize_one(data: bytes, max_pixels: int) -> NormalizedImage | None:
    """Pillow 偶尔抛不常见的异常：单张图出错只丢这张，不让整份文档解析失败。"""
    try:
        return normalize_image(data, max_pixels=max_pixels)
    except Exception:
        logger.warning("图片处理出错，这张图不送识别", exc_info=True)
        return None


async def save_figures(
    ctx: KnowledgeWorkerContext, document_id: str, images: Mapping[str, bytes]
) -> frozenset[str]:
    """images 的键是原始字节的 sha256。处理好再存（处理在线程里、写对象并发），返回存好的摘要。"""
    if not images:
        return frozenset()
    max_pixels = ctx.settings.knowledge_figure_max_pixels
    normalized = await asyncio.to_thread(_normalize_all, images, max_pixels)

    async def put(item: tuple[str, NormalizedImage]) -> None:
        digest, image = item
        key = parsed_figure_key(document_id, digest)
        await write_object(ctx.storage, key, image.data, content_type=image.mime_type)

    await gather_bounded(normalized.items(), put, concurrency=STORE_CONCURRENCY)
    return frozenset(normalized)


async def store_figures(
    ctx: KnowledgeWorkerContext,
    document_id: str,
    parsed: ParsedDocument,
    decision: ParseDecision,
) -> frozenset[str]:
    """返回存好的图片 sha256；知识库没开图片理解时插件不留字节，这里什么都不做。"""
    if not parsed.figure_images or decision.whole_file:
        return frozenset()
    digests = wanted_figures(parsed.figures or (), parsed.figure_images, decision.ocr_pages)
    images = {digest: parsed.figure_images[digest] for digest in digests}
    return await save_figures(ctx, document_id, images)


def next_stage_after(blocks: Iterable[Block]) -> tuple[DocumentStage, str]:
    """解析或 OCR 完成之后的下一阶段和要投递的任务。"""
    if any(block.kind is BlockKind.FIGURE for block in blocks):
        return DocumentStage.FIGURE, task_names.DESCRIBE_FIGURES
    return DocumentStage.CHUNK, task_names.CHUNK_DOCUMENT
