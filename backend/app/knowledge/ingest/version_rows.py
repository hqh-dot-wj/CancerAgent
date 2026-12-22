"""分块阶段的纯计算部分：从解析结果算出一个版本的段落行和分块行（knowledge-v1.md 第 5、6.3 节）。

清洗原文 → 插回图片描述（knowledge-figures-v1.md 第 6 节）→ 分段 → 套手改（knowledge-admin-v2.md
第 4 节）→ 分块 → tsv 与 content_sha。不碰数据库和对象存储，chunk_stage.py 在线程里调用。
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from app.core.utils import sha256_hex, uuid7
from app.knowledge.enums import ChunkSourceType
from app.knowledge.ingest import manual_edits
from app.knowledge.ingest.chunking import ParagraphDraft, build_chunks, build_paragraphs
from app.knowledge.ingest.cleaning import CleaningStats, clean_with_stats, normalize_blocks
from app.knowledge.ingest.figures.insert import describe_blocks
from app.knowledge.ingest.figures.state import FigureItem
from app.knowledge.ingest.parsing import Block, BlockKind
from app.knowledge.schemas.common import ChunkPolicy
from app.knowledge.text import ANALYZER_VERSION, TermTrie, build_tsvector, embed_text, paragraph_sha
from app.model_hub.catalog import estimate_text_tokens

__all__ = [
    "ParagraphCarryOver",
    "VersionRows",
    "VersionTarget",
    "build_version_rows",
    "prepare_blocks",
]


@dataclass(frozen=True, slots=True)
class VersionTarget:
    """要写的版本：分块时的 term_version 一并记下，术语再变时据此补算。"""

    document_id: uuid.UUID
    kb_id: uuid.UUID
    version: int
    term_version: int


@dataclass(slots=True)
class VersionRows:
    """一个版本的段落行和分块行（列名即 ORM 属性名），position 都从 0 连续编号。"""

    paragraphs: list[dict[str, Any]] = field(default_factory=list)
    chunks: list[dict[str, Any]] = field(default_factory=list)
    manual: manual_edits.ManualPlan | None = None  # 手改的继承结果（knowledge-admin-v2.md 第 4 节）
    cleaning: CleaningStats = field(default_factory=CleaningStats)  # 写进 parse_report.cleaning


@dataclass(frozen=True, slots=True)
class ParagraphCarryOver:
    """文档重建时按段落 content_sha 从旧版本继承的人工设置：启停状态与关联问题。"""

    enabled: bool = True
    questions: tuple[str, ...] = ()


class _RowBuilder:
    def __init__(
        self,
        target: VersionTarget,
        policy: ChunkPolicy,
        terms: TermTrie,
        carry_over: Mapping[str, ParagraphCarryOver] | None = None,
    ) -> None:
        self._target = target
        self._policy = policy
        self._terms = terms
        self._carry_over = carry_over or {}
        self.rows = VersionRows()

    def add(self, draft: ParagraphDraft) -> None:
        paragraph_id = uuid7()
        sha = paragraph_sha(draft.content)
        carried = self._carry_over.get(sha)
        para_enabled = carried.enabled if carried is not None else True
        self.rows.paragraphs.append(
            {
                "id": paragraph_id,
                "kb_id": self._target.kb_id,
                "document_id": self._target.document_id,
                "doc_version": self._target.version,
                "position": len(self.rows.paragraphs),
                "title_path": list(draft.title_path),
                "content": draft.content,
                "content_sha": sha,
                "page_start": draft.page_start,
                "page_end": draft.page_end,
                "token_count": estimate_text_tokens(draft.content),
                "enabled": para_enabled,
            }
        )
        for content in build_chunks(draft, self._policy):
            self.rows.chunks.append(
                self._chunk(paragraph_id, draft.title_path, content, ChunkSourceType.BODY)
            )
        if carried is not None:
            for question in carried.questions:
                self.rows.chunks.append(
                    self._chunk(paragraph_id, draft.title_path, question, ChunkSourceType.QUESTION)
                )

    def _chunk(
        self,
        paragraph_id: uuid.UUID,
        title_path: Sequence[str],
        content: str,
        source_type: ChunkSourceType = ChunkSourceType.BODY,
    ) -> dict[str, Any]:
        return {
            "id": uuid7(),
            "kb_id": self._target.kb_id,
            "document_id": self._target.document_id,
            "paragraph_id": paragraph_id,
            "doc_version": self._target.version,
            "position": len(self.rows.chunks),
            "source_type": source_type.value,
            "content": content,
            "content_sha": sha256_hex(embed_text(title_path, content)),
            "tsv": build_tsvector(title_path, content, self._terms),
            "analyzer_version": ANALYZER_VERSION,
            "term_version": self._target.term_version,
            "enabled": False,
        }


def prepare_blocks(
    blocks: Sequence[Block], figures: Mapping[str, FigureItem] | None = None
) -> tuple[tuple[Block, ...], CleaningStats]:
    """清洗原文，再把图片描述插回 FIGURE 块的位置，只对描述做逐块规整。

    先插回再清洗时，插在页末的描述会把页脚挤出「每页末两行」，页脚就删不掉了；描述也不该参与
    页眉页脚、水印的判断（同一张图每页一份描述，会被当成页脚删掉）。清洗统计只算原文。
    """
    cleaned, stats = clean_with_stats(blocks)
    if not any(block.kind is BlockKind.FIGURE for block in cleaned):
        return cleaned, stats
    return normalize_blocks(describe_blocks(cleaned, figures or {})), stats


def build_version_rows(
    target: VersionTarget,
    blocks: Sequence[Block],
    policy: ChunkPolicy,
    terms: TermTrie,
    *,
    carry_over: Mapping[str, ParagraphCarryOver] | None = None,
    manual: manual_edits.ManualEdits = manual_edits.NO_MANUAL_EDITS,
    figures: Mapping[str, FigureItem] | None = None,
    ocr_pages: Collection[int] = (),
) -> VersionRows:
    """清洗 → 插回描述 → 分段 → 套手改 → 分块 → tsv 与 content_sha。在线程里跑（jieba 是 CPU 活）。

    figures 是 figures.json 的条目（没有描述的 FIGURE 块丢掉）；ocr_pages 是送了 OCR 的页。
    """
    prepared, stats = prepare_blocks(blocks, figures)
    drafts = build_paragraphs(prepared, policy, ocr_pages=ocr_pages)
    builder = _RowBuilder(target, policy, terms, carry_over)
    plan = manual_edits.plan_manual_edits(drafts, manual)
    for item in plan.paragraphs:
        builder.add(item.draft)
    manual_edits.mark_origins(builder.rows.paragraphs, plan)
    builder.rows.manual = plan
    builder.rows.cleaning = stats
    return builder.rows
