"""原文件下载链接与分块列表（knowledge-admin-v2.md 第 3.2、3.3 节）。

- 下载：对象存储按浏览器可达的地址预签名，Content-Disposition 带原文件名；上传中（对象可能还不在）、
  删除中的文档 409 DOCUMENT_STATE_CONFLICT。下载原文件是数据外带，每次签发都记审计；
- 分块：只列正在提供检索的版本，按位置排序、位置游标翻页；paragraph_id 只看一个段落的。
"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.pagination import (
    CursorPage,
    CursorPayload,
    capped_count,
    decode_cursor,
    encode_cursor,
)
from app.core.utils import utcnow
from app.iam.resource_deps import AuthorizedResource
from app.knowledge.bases_service import KnowledgeContext, kb_id_of, record_kb_event
from app.knowledge.documents_service import find_document
from app.knowledge.enums import DocumentStatus
from app.knowledge.errors import document_state_conflict
from app.knowledge.paging import invalid_cursor
from app.knowledge.paragraph_chunks import paragraph_uuid
from app.knowledge.ports import ObjectStorage
from app.knowledge.schemas.documents_admin import ChunkOut, DownloadLinkOut
from app.knowledge.tables import ChunkTable

__all__ = ["DOWNLOAD_URL_TTL_SECONDS", "document_download_link", "list_chunks"]

DOWNLOAD_URL_TTL_SECONDS = 300  # 链接拿到就用：五分钟足够浏览器开始下载
_NO_DOWNLOAD = frozenset({DocumentStatus.UPLOADING.value, DocumentStatus.DELETING.value})


async def document_download_link(
    ctx: KnowledgeContext,
    resource: AuthorizedResource,
    document_id: str,
    *,
    storage: ObjectStorage,
) -> DownloadLinkOut:
    row = await find_document(ctx.session, kb_id_of(resource), document_id)
    if row.status in _NO_DOWNLOAD:
        raise document_state_conflict(f"文档当前为 {row.status}，不能下载原文件")
    url = storage.presign_get_url(
        row.storage_key, expires_in=DOWNLOAD_URL_TTL_SECONDS, filename=row.name
    )
    summary = {"document_id": str(row.id), "name": row.name}
    await record_kb_event(ctx, "knowledge.document.download", resource.ref, summary)
    return DownloadLinkOut(
        url=url,
        expires_at=utcnow() + timedelta(seconds=DOWNLOAD_URL_TTL_SECONDS),
        filename=row.name,
    )


def _chunk_cursor(row: ChunkTable) -> str:
    return encode_cursor(CursorPayload(sort_value=str(row.position), id=str(row.id)))


def _position_after(cursor: str) -> int:
    try:
        return int(decode_cursor(cursor).sort_value)
    except ValueError as exc:
        raise invalid_cursor() from exc


def _chunk_out(row: ChunkTable) -> ChunkOut:
    return ChunkOut(
        id=str(row.id),
        paragraph_id=str(row.paragraph_id),
        position=row.position,
        source_type=row.source_type,
        content=row.content,
        enabled=row.enabled,
    )


async def list_chunks(
    session: AsyncSession,
    resource: AuthorizedResource,
    document_id: str,
    *,
    paragraph_id: str | None,
    cursor: str | None,
    limit: int,
) -> CursorPage[ChunkOut]:
    """还没有可用版本时为空页；paragraph_id 不是合法 UUID 时 404 PARAGRAPH_NOT_FOUND。"""
    doc = await find_document(session, kb_id_of(resource), document_id)
    table = ChunkTable
    conditions = [table.document_id == doc.id, table.doc_version == doc.active_version]
    if paragraph_id is not None:
        conditions.append(table.paragraph_id == paragraph_uuid(paragraph_id))
    total, capped = await capped_count(session, select(table.id).where(*conditions))
    stmt = select(table).where(*conditions)
    if cursor is not None:
        stmt = stmt.where(table.position > _position_after(cursor))
    rows = list((await session.execute(stmt.order_by(table.position).limit(limit + 1))).scalars())
    page, has_more = rows[:limit], len(rows) > limit
    return CursorPage(
        items=[_chunk_out(row) for row in page],
        next_cursor=_chunk_cursor(page[-1]) if has_more else None,
        has_more=has_more,
        total=total,
        total_capped=capped,
    )
