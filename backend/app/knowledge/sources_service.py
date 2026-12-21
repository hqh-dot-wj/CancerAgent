"""多源知识导入服务：FAQ 结构化直导、受控网页抓取入库与增量刷新（knowledge-v2.md 第 2.1 节）。

- FAQ 直导：每条 QA 的 answer 独立成一个段落，question 与 similar_questions 存为该段落下的
  ChunkSourceType.QUESTION 分块；同时写出原文件与 blocks.json 后直接进入 embed 阶段，
  由 worker 异步完成全写集合向量化并收尾；
- 网页导入：要求知识库开启 allow_external_parse，经 WebFetcher（生产为 SafeHttpClient）受控抓取，
  存入对象存储后投递 parse 阶段；
- 网页刷新：比对新抓取字节的 sha256，内容未变时不重跑解析与向量化（changed=False）。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlparse

from pydantic import ValidationError
from sqlalchemy import insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.storage import (
    parsed_blocks_key,
    parsed_markdown_key,
    raw_document_key,
    sanitize_filename,
)
from app.core.utils import sha256_hex, utcnow, uuid7
from app.iam.resource_deps import AuthorizedResource
from app.knowledge import task_names
from app.knowledge.bases_service import (
    STAGE_TASKS,
    KnowledgeContext,
    dispatch,
    kb_event,
    kb_id_of,
    lock_kb,
    record_kb_event,
    reject,
    restart_values,
)
from app.knowledge.counts import refresh_kb_counts_after_commit
from app.knowledge.documents_service import lock_document
from app.knowledge.enums import (
    ChunkSourceType,
    DocumentSourceType,
    DocumentStage,
    DocumentStatus,
)
from app.knowledge.errors import (
    document_duplicate,
    document_state_conflict,
    faq_items_invalid,
    web_fetch_failed,
    web_requires_external_parse,
    web_source_required,
)
from app.knowledge.ingest.chunking import ParagraphDraft, build_chunks
from app.knowledge.ingest.parsing.ir import Block, BlockKind, ParsedDocument, dump_blocks
from app.knowledge.paragraph_questions import normalize_questions
from app.knowledge.ports import FetchedWebPage, ObjectStorage, TaskQueue, WebFetcher
from app.knowledge.schemas.common import ChunkPolicy
from app.knowledge.schemas.documents import DocumentOut, normalize_document_tags
from app.knowledge.schemas.sources import FaqImportIn, FaqItemIn, WebImportIn, WebRefreshOut
from app.knowledge.tables import ChunkTable, DocumentTable, KnowledgeBaseTable, ParagraphTable
from app.knowledge.text import (
    ANALYZER_VERSION,
    TermTrie,
    build_tsvector,
    embed_text,
    paragraph_sha,
    term_trie_for,
)
from app.model_hub.catalog import estimate_text_tokens

__all__ = ["import_faq", "import_web_page", "refresh_web_document"]

MARKDOWN_MIME = "text/markdown"
HTML_MIME = "text/html"
WEB_MAX_DEFAULT_BYTES = 5 * 1024 * 1024
WEB_TITLE_SCAN_BYTES = 65536
TITLE_NAME_MAX_CHARS = 80
_DELETING = DocumentStatus.DELETING.value
_ALLOWED_WEB_TYPES = frozenset(
    {"text/html", "application/xhtml+xml", "text/plain", "text/markdown"}
)


class _HtmlTitleExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._in_title = False
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        _ = attrs
        if tag.lower() == "title":
            self._in_title = True

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.parts.append(data)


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


def _ensure_md_filename(raw_name: str) -> str:
    cleaned = sanitize_filename(raw_name)
    lower = cleaned.lower()
    if lower.endswith((".md", ".markdown")):
        return cleaned
    return f"{cleaned}.md"


async def _find_duplicate(
    session: AsyncSession, kb_id: uuid.UUID, sha256: str, *, exclude_id: uuid.UUID | None = None
) -> uuid.UUID | None:
    stmt = select(DocumentTable.id).where(
        DocumentTable.kb_id == kb_id,
        DocumentTable.sha256 == sha256,
        DocumentTable.status != _DELETING,
    )
    if exclude_id is not None:
        stmt = stmt.where(DocumentTable.id != exclude_id)
    return (await session.execute(stmt.limit(1))).scalar_one_or_none()


async def _insert_doc_unique(session: AsyncSession, row: DocumentTable) -> None:
    try:
        async with session.begin_nested():
            session.add(row)
    except IntegrityError:
        dup = await _find_duplicate(session, row.kb_id, row.sha256)
        if dup is not None:
            raise document_duplicate(str(dup)) from None
        raise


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
        _append_faq_blocks(blocks, md_sections, category=category, question=question, answer=answer)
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
    *,
    category: str,
    question: str,
    answer: str,
) -> None:
    heading_level = 1
    if category:
        blocks.append(Block(BlockKind.HEADING, category, level=1))
        heading_level = 2
    blocks.append(Block(BlockKind.HEADING, question, level=heading_level))
    blocks.append(Block(BlockKind.PARAGRAPH, answer))
    md_sections.append(f"## {question}\n\n{answer}")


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
    filename = _ensure_md_filename(data.name)
    kb = await lock_kb(ctx.session, kb_id_of(resource), exclusive=False)
    terms = await term_trie_for(ctx.session, {kb.id: kb.term_version})
    document_id = uuid7()
    scope = _FaqScope(kb.id, document_id, _faq_policy(kb.chunk_policy), terms, kb.term_version)
    prepared = _prepare_faq_rows(scope, data.items)
    digest = sha256_hex(prepared.markdown_bytes)
    dup = await _find_duplicate(ctx.session, kb.id, digest)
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
    await _insert_doc_unique(ctx.session, row)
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


def _derive_web_filename(page: FetchedWebPage, custom_name: str | None) -> str:
    ext = _extension_for_mime(page.content_type)
    if custom_name:
        cleaned = sanitize_filename(custom_name)
        if cleaned.lower().endswith((".html", ".htm", ".md", ".txt")):
            return cleaned
        return f"{cleaned}{ext}"
    title = _extract_html_title(page.body) if ext == ".html" else ""
    if title:
        try:
            return f"{sanitize_filename(title[:TITLE_NAME_MAX_CHARS])}{ext}"
        except ValueError:
            pass
    parsed = urlparse(page.final_url)
    tail = (parsed.path.rstrip("/").rsplit("/", 1)[-1] or parsed.hostname or "webpage").strip()
    try:
        base = sanitize_filename(tail[:TITLE_NAME_MAX_CHARS])
    except ValueError:
        base = "webpage"
    return base if base.lower().endswith((".html", ".htm", ".md", ".txt")) else f"{base}{ext}"


def _extension_for_mime(content_type: str) -> str:
    if content_type == "text/markdown":
        return ".md"
    if content_type == "text/plain":
        return ".txt"
    return ".html"


def _extract_html_title(body: bytes) -> str:
    parser = _HtmlTitleExtractor()
    try:
        parser.feed(body[:WEB_TITLE_SCAN_BYTES].decode("utf-8", errors="ignore"))
    except Exception:
        return ""
    return " ".join("".join(parser.parts).split()).strip()


async def _fetch_checked_page(
    ctx: KnowledgeContext, kb: KnowledgeBaseTable, url: str, fetcher: WebFetcher
) -> FetchedWebPage:
    if not kb.allow_external_parse:
        event = kb_event(ctx, "knowledge.document.import_web", kb_ref_from(kb), {"url": url})
        raise await reject(ctx, web_requires_external_parse(), event)
    max_bytes = min(ctx.settings.knowledge_upload_max_bytes, WEB_MAX_DEFAULT_BYTES)
    page = await fetcher.fetch(url, max_bytes=max_bytes)
    if page.content_type not in _ALLOWED_WEB_TYPES:
        raise web_fetch_failed(f"不支持的网页内容类型：{page.content_type}")
    if not page.body.strip():
        raise web_fetch_failed("抓取到的网页内容为空")
    return page


def kb_ref_from(kb: KnowledgeBaseTable) -> Any:
    from app.knowledge.bases_service import kb_ref

    return kb_ref(kb)


async def import_web_page(
    ctx: KnowledgeContext,
    resource: AuthorizedResource,
    data: WebImportIn,
    *,
    storage: ObjectStorage,
    fetcher: WebFetcher,
    queue: TaskQueue,
) -> DocumentOut:
    """受控抓取外部网页并进入 parse -> chunk -> embed 入库流水线。"""
    tags = normalize_document_tags(data.tags)
    kb_preview = await ctx.session.get(KnowledgeBaseTable, kb_id_of(resource))
    if kb_preview is None:
        from app.iam.resource_deps import resource_not_found

        raise resource_not_found()
    page = await _fetch_checked_page(ctx, kb_preview, data.url, fetcher)
    filename = _derive_web_filename(page, data.name)
    digest = sha256_hex(page.body)
    kb = await lock_kb(ctx.session, kb_id_of(resource), exclusive=False)
    dup = await _find_duplicate(ctx.session, kb.id, digest)
    if dup is not None:
        raise document_duplicate(str(dup))
    document_id = uuid7()
    raw_key = raw_document_key(str(kb.id), str(document_id), filename)
    mime = HTML_MIME if page.content_type == "application/xhtml+xml" else page.content_type
    await storage.put_bytes(raw_key, page.body, content_type=mime)
    row = DocumentTable(
        id=document_id,
        kb_id=kb.id,
        name=filename,
        mime_type=mime,
        size_bytes=len(page.body),
        sha256=digest,
        storage_key=raw_key,
        status=DocumentStatus.PROCESSING.value,
        stage=DocumentStage.PARSE.value,
        enabled=True,
        active_version=0,
        parse_report={},
        attempts=0,
        uploaded_by=ctx.principal.user_id,
        source_type=DocumentSourceType.WEB.value,
        source_url=page.final_url,
        tags=tags,
        expires_at=data.expires_at,
    )
    await _insert_doc_unique(ctx.session, row)
    summary = {"document_id": str(document_id), "name": filename, "url": page.final_url}
    await record_kb_event(ctx, "knowledge.document.import_web", resource.ref, summary)
    await refresh_kb_counts_after_commit(ctx.session, kb.id)
    await dispatch(queue, STAGE_TASKS[DocumentStage.PARSE], document_id)
    return DocumentOut.from_row(row)


async def refresh_web_document(
    ctx: KnowledgeContext,
    resource: AuthorizedResource,
    document_id: str,
    *,
    storage: ObjectStorage,
    fetcher: WebFetcher,
    queue: TaskQueue,
) -> WebRefreshOut:
    """重新抓取网页来源：sha256 未变时零开销跳过重建；有变时启动双版本无中断重建。"""
    kb_id = kb_id_of(resource)
    kb_row = await ctx.session.get(KnowledgeBaseTable, kb_id)
    doc_preview = await ctx.session.get(DocumentTable, _doc_uuid(document_id))
    if kb_row is None or doc_preview is None or doc_preview.kb_id != kb_id:
        from app.knowledge.errors import document_not_found

        raise document_not_found()
    if doc_preview.source_type != DocumentSourceType.WEB.value or not doc_preview.source_url:
        raise web_source_required()
    if doc_preview.status not in (DocumentStatus.READY.value, DocumentStatus.FAILED.value):
        raise document_state_conflict(f"文档当前为 {doc_preview.status}，无法刷新网页")
    page = await _fetch_checked_page(ctx, kb_row, doc_preview.source_url, fetcher)
    digest = sha256_hex(page.body)
    row = await lock_document(ctx.session, kb_id, document_id)
    if row.status == DocumentStatus.READY.value and row.sha256 == digest:
        row.updated_at = utcnow()
        await ctx.session.flush()
        return WebRefreshOut(document=DocumentOut.from_row(row), changed=False)
    dup = await _find_duplicate(ctx.session, kb_id, digest, exclude_id=row.id)
    if dup is not None:
        raise document_duplicate(str(dup))
    await storage.put_bytes(row.storage_key, page.body, content_type=row.mime_type)
    row.sha256 = digest
    row.size_bytes = len(page.body)
    for field_name, val in restart_values(DocumentStage.PARSE).items():
        setattr(row, field_name, val)
    await ctx.session.flush()
    summary = {"document_id": str(row.id), "url": row.source_url, "changed": True}
    await record_kb_event(ctx, "knowledge.document.refresh_web", resource.ref, summary)
    await ctx.session.commit()
    await dispatch(queue, STAGE_TASKS[DocumentStage.PARSE], row.id)
    return WebRefreshOut(document=DocumentOut.from_row(row), changed=True)


def _doc_uuid(raw: str) -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except ValueError:
        from app.knowledge.errors import document_not_found

        raise document_not_found() from None
