"""FAQ 结构化直导（knowledge-v2.md 第 2.1 节）。

每条 QA 的 answer 独立成一个段落，question 与 similar_questions 存为该段落下的
ChunkSourceType.QUESTION 分块；同时写出原文件与 blocks.json 后直接进入 embed 阶段，
由 worker 异步完成全写集合向量化并收尾。

原文件（Markdown）和 blocks.json 同构：分类和上一条不同时另起「# 分类」，问题在分类下用
「## 问题」，没有分类的问题用「# 问题」。这样「重新解析」后标题路径里的分类不丢，按原文件去重时
只有分类不同的两次导入也不会被判成重复。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError
from sqlalchemy import insert

from app.core.storage import parsed_blocks_key, parsed_markdown_key, raw_document_key
from app.core.utils import sha256_hex, uuid7
from app.iam.resource_deps import AuthorizedResource
from app.knowledge import task_names
from app.knowledge.bases_service import KnowledgeContext, kb_id_of, lock_kb, record_kb_event
from app.knowledge.counts import refresh_kb_counts_after_commit
from app.knowledge.dispatch import dispatch
from app.knowledge.enums import (
    ChunkSourceType,
    DocumentSourceType,
    DocumentStage,
    DocumentStatus,
)
from app.knowledge.errors import document_duplicate, faq_items_invalid
from app.knowledge.ingest.chunking import ParagraphDraft, build_chunks
from app.knowledge.ingest.parsing.ir import Block, BlockKind, ParsedDocument, dump_blocks
from app.knowledge.paragraph_questions import normalize_questions
from app.knowledge.ports import ObjectStorage, TaskQueue
from app.knowledge.schemas.common import ChunkPolicy
from app.knowledge.schemas.documents import DocumentOut, normalize_document_tags
from app.knowledge.schemas.sources import FaqImportIn, FaqItemIn
from app.knowledge.sources_common import ensure_md_filename, find_duplicate, insert_doc_unique
from app.knowledge.tables import ChunkTable, DocumentTable, ParagraphTable
from app.knowledge.text import (
    ANALYZER_VERSION,
    TermTrie,
    build_tsvector,
    embed_text,
    paragraph_sha,
    term_trie_for,
)
from app.model_hub.catalog import estimate_text_tokens

__all__ = ["import_faq"]

MARKDOWN_MIME = "text/markdown"


@dataclass(frozen=True, slots=True)
class _PreparedFaq:
    markdown_bytes: bytes
    blocks_bytes: bytes
    paragraphs: list[dict[str, Any]]
    chunks: list[dict[str, Any]]


def _faq_policy(raw: dict[str, Any] | None) -> ChunkPolicy:
    try:
        return ChunkPolicy.model_validate(raw or {})
    except ValidationError:
        return ChunkPolicy.model_validate({})


@dataclass(frozen=True, slots=True)
class _FaqScope:
    kb_id: uuid.UUID
    document_id: uuid.UUID
    policy: ChunkPolicy
    terms: TermTrie
    term_version: int


def _prepare_faq_rows(scope: _FaqScope, items: Sequence[FaqItemIn]) -> _PreparedFaq:
    paragraphs: list[dict[str, Any]] = []
    chunks: list[dict[str, Any]] = []
    blocks: list[Block] = []
    md_sections: list[str] = []
    previous_category = ""
    for item in items:
        question = item.question.strip()
        answer = item.answer.strip()
        if not question or not answer:
            raise faq_items_invalid("每条问答的标准问题与标准答案均不能为空")
        category = (item.category or "").strip()
        titles = (category, question) if category else (question,)
        questions = normalize_questions([question, *item.similar_questions])
        para_id = uuid7()
        paragraphs.append(
            _faq_paragraph_row(
                scope, para_id, position=len(paragraphs), titles=titles, answer=answer
            )
        )
        draft = ParagraphDraft(title_path=titles, content=answer)
        for body_piece in build_chunks(draft, scope.policy):
            chunks.append(
                _faq_chunk_row(
                    scope, para_id, len(chunks), (titles, body_piece, ChunkSourceType.BODY)
                )
            )
        for q_piece in questions:
            chunks.append(
                _faq_chunk_row(
                    scope, para_id, len(chunks), (titles, q_piece, ChunkSourceType.QUESTION)
                )
            )
        _append_faq_blocks(
            blocks,
            md_sections,
            (category, question, answer),
            same_category=category == previous_category,
        )
        previous_category = category
    md_bytes = ("\n\n".join(md_sections) + "\n").encode("utf-8")
    blocks_bytes = dump_blocks(ParsedDocument(blocks=tuple(blocks), page_count=None))
    return _PreparedFaq(md_bytes, blocks_bytes, paragraphs, chunks)


def _faq_paragraph_row(
    scope: _FaqScope,
    paragraph_id: uuid.UUID,
    *,
    position: int,
    titles: Sequence[str],
    answer: str,
) -> dict[str, Any]:
    return {
        "id": paragraph_id,
        "kb_id": scope.kb_id,
        "document_id": scope.document_id,
        "doc_version": 1,
        "position": position,
        "title_path": list(titles),
        "content": answer,
        "content_sha": paragraph_sha(answer),
        "page_start": None,
        "page_end": None,
        "token_count": estimate_text_tokens(answer),
        "enabled": True,
    }


def _faq_chunk_row(
    scope: _FaqScope,
    paragraph_id: uuid.UUID,
    position: int,
    piece: tuple[Sequence[str], str, ChunkSourceType],
) -> dict[str, Any]:
    titles, content, kind = piece
    return {
        "id": uuid7(),
        "kb_id": scope.kb_id,
        "document_id": scope.document_id,
        "paragraph_id": paragraph_id,
        "doc_version": 1,
        "position": position,
        "source_type": kind.value,
        "content": content,
        "content_sha": sha256_hex(embed_text(titles, content)),
        "tsv": build_tsvector(titles, content, scope.terms),
        "analyzer_version": ANALYZER_VERSION,
        "term_version": scope.term_version,
        "enabled": False,
    }


def _append_faq_blocks(
    blocks: list[Block],
    md_sections: list[str],
    item: tuple[str, str, str],
    *,
    same_category: bool,
) -> None:
    """一条问答写进 blocks 和原文件；分类和上一条相同时不重复写分类标题。"""
    category, question, answer = item
    heading_level = 1
    if category:
        heading_level = 2
        if not same_category:
            blocks.append(Block(BlockKind.HEADING, category, level=1))
            md_sections.append(f"# {category}")
    blocks.append(Block(BlockKind.HEADING, question, level=heading_level))
    blocks.append(Block(BlockKind.PARAGRAPH, answer))
    md_sections.append(f"{'#' * heading_level} {question}\n\n{answer}")


async def import_faq(
    ctx: KnowledgeContext,
    resource: AuthorizedResource,
    data: FaqImportIn,
    *,
    storage: ObjectStorage,
    queue: TaskQueue,
) -> DocumentOut:
    """结构化直导 FAQ 问答对：写对象存储 + 建段落与正文/关联问题分块 → 投递 embed_document。"""
    tags = normalize_document_tags(data.tags)
    filename = ensure_md_filename(data.name)
    kb = await lock_kb(ctx.session, kb_id_of(resource), exclusive=False)
    terms = await term_trie_for(ctx.session, {kb.id: kb.term_version})
    document_id = uuid7()
    scope = _FaqScope(kb.id, document_id, _faq_policy(kb.chunk_policy), terms, kb.term_version)
    prepared = _prepare_faq_rows(scope, data.items)
    digest = sha256_hex(prepared.markdown_bytes)
    dup = await find_duplicate(ctx.session, kb.id, digest)
    if dup is not None:
        raise document_duplicate(str(dup))
    raw_key = raw_document_key(str(kb.id), str(document_id), filename)
    await _store_faq_objects(storage, str(document_id), raw_key, prepared)
    row = DocumentTable(
        id=document_id,
        kb_id=kb.id,
        name=filename,
        mime_type=MARKDOWN_MIME,
        size_bytes=len(prepared.markdown_bytes),
        sha256=digest,
        storage_key=raw_key,
        status=DocumentStatus.PROCESSING.value,
        stage=DocumentStage.EMBED.value,
        enabled=True,
        active_version=0,
        build_version=1,
        parse_report={"faq_count": len(data.items)},
        attempts=0,
        uploaded_by=ctx.principal.user_id,
        source_type=DocumentSourceType.FAQ.value,
        tags=tags,
        expires_at=data.expires_at,
    )
    await insert_doc_unique(ctx.session, row)
    await ctx.session.execute(insert(ParagraphTable), prepared.paragraphs)
    await ctx.session.execute(insert(ChunkTable), prepared.chunks)
    summary = {"document_id": str(document_id), "name": filename, "faq_count": len(data.items)}
    await record_kb_event(ctx, "knowledge.document.import_faq", resource.ref, summary)
    await refresh_kb_counts_after_commit(ctx.session, kb.id)
    await dispatch(queue, task_names.EMBED_DOCUMENT, document_id)
    return DocumentOut.from_row(row)


async def _store_faq_objects(
    storage: ObjectStorage, doc_id: str, raw_key: str, prepared: _PreparedFaq
) -> None:
    await storage.put_bytes(raw_key, prepared.markdown_bytes, content_type=MARKDOWN_MIME)
    await storage.put_bytes(
        parsed_blocks_key(doc_id), prepared.blocks_bytes, content_type="application/json"
    )
    await storage.put_bytes(
        parsed_markdown_key(doc_id), prepared.markdown_bytes, content_type=MARKDOWN_MIME
    )
