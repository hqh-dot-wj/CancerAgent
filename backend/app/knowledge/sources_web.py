"""受控网页导入与增量刷新（knowledge-v2.md 第 2.1 节）。

- 网页导入：要求知识库开启 allow_external_parse，经 WebFetcher（生产为 SafeHttpClient）受控抓取，
  存入对象存储后投递 parse 阶段；
- 网页刷新：比对新抓取字节的 sha256，内容未变时不重跑解析与向量化（changed=False）。
"""

from __future__ import annotations

from html.parser import HTMLParser
from urllib.parse import urlparse

from app.core.storage import raw_document_key, sanitize_filename
from app.core.utils import sha256_hex, utcnow, uuid7
from app.iam.resource_deps import AuthorizedResource
from app.knowledge.bases_service import (
    STAGE_TASKS,
    KnowledgeContext,
    kb_event,
    kb_id_of,
    lock_kb,
    record_kb_event,
    reject,
    restart_values,
)
from app.knowledge.counts import refresh_kb_counts_after_commit
from app.knowledge.dispatch import dispatch
from app.knowledge.documents_service import lock_document
from app.knowledge.enums import DocumentSourceType, DocumentStage, DocumentStatus
from app.knowledge.errors import (
    document_duplicate,
    document_state_conflict,
    web_fetch_failed,
    web_requires_external_parse,
    web_source_required,
)
from app.knowledge.ports import FetchedWebPage, ObjectStorage, TaskQueue, WebFetcher
from app.knowledge.schemas.documents import DocumentOut, normalize_document_tags
from app.knowledge.schemas.sources import WebImportIn, WebRefreshOut
from app.knowledge.sources_common import doc_uuid, find_duplicate, insert_doc_unique, kb_ref_from
from app.knowledge.tables import DocumentTable, KnowledgeBaseTable

__all__ = ["import_web_page", "refresh_web_document"]

HTML_MIME = "text/html"
WEB_MAX_DEFAULT_BYTES = 5 * 1024 * 1024
WEB_TITLE_SCAN_BYTES = 65536
TITLE_NAME_MAX_CHARS = 80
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
    dup = await find_duplicate(ctx.session, kb.id, digest)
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
    await insert_doc_unique(ctx.session, row)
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
    doc_preview = await ctx.session.get(DocumentTable, doc_uuid(document_id))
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
    dup = await find_duplicate(ctx.session, kb_id, digest, exclude_id=row.id)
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
