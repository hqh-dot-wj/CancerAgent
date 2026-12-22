"""文档的列表筛选与详情读数（knowledge-admin-v2.md 第 3.2 节）。只读，不加锁。

- 列表按上传时间倒序；tags 命中任一即可（走 GIN 索引的 &&），expired 为 true 只看已过期、
  false 只看未过期（含没设有效期的），不传不过滤；
- 详情的计数都只数正在提供检索的版本：chunk_count 只数正文分块，关联问题在 question_count，
  和库级的口径一致（库级只数启用的，这里数全部）；三项手改计数给重建前的确认框用。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.pagination import CursorPage
from app.iam.resource_deps import AuthorizedResource
from app.knowledge.bases_service import kb_id_of
from app.knowledge.documents_service import find_document
from app.knowledge.enums import (
    ChunkSourceType,
    DocumentSourceType,
    DocumentStatus,
    ParagraphOrigin,
)
from app.knowledge.paging import name_filter, newest_first_page, time_cursor
from app.knowledge.schemas.documents import (
    DocumentDetailOut,
    DocumentOut,
    normalize_document_tags,
)
from app.knowledge.tables import ChunkTable, DocumentTable, ParagraphTable

__all__ = ["DocumentFilters", "document_conditions", "get_document", "list_documents"]


@dataclass(frozen=True, slots=True)
class DocumentFilters:
    status: DocumentStatus | None = None
    q: str | None = None
    tags: tuple[str, ...] = ()
    source_type: DocumentSourceType | None = None
    expired: bool | None = None


def _expiry_condition(expired: bool) -> ColumnElement[bool]:
    expires_at = DocumentTable.expires_at
    if expired:
        return expires_at <= func.now()
    return or_(expires_at.is_(None), expires_at > func.now())


def document_conditions(kb_id: uuid.UUID, filters: DocumentFilters) -> list[ColumnElement[bool]]:
    """标签按单个文档的同一套规则规范化后再比较；不合法时 400 DOCUMENT_TAG_INVALID。"""
    table = DocumentTable
    conditions: list[ColumnElement[bool]] = [table.kb_id == kb_id]
    if filters.status is not None:
        conditions.append(table.status == filters.status.value)
    matched = name_filter(table.name, filters.q)
    if matched is not None:
        conditions.append(matched)
    tags = normalize_document_tags(filters.tags)
    if tags:
        conditions.append(table.tags.overlap(tags))
    if filters.source_type is not None:
        conditions.append(table.source_type == filters.source_type.value)
    if filters.expired is not None:
        conditions.append(_expiry_condition(filters.expired))
    return conditions


async def list_documents(
    session: AsyncSession,
    resource: AuthorizedResource,
    filters: DocumentFilters,
    *,
    cursor: str | None,
    limit: int,
) -> CursorPage[DocumentOut]:
    table = DocumentTable
    page = await newest_first_page(
        session,
        table,
        document_conditions(kb_id_of(resource), filters),
        keys=(table.created_at, table.id),
        cursor=cursor,
        limit=limit,
    )
    items = [DocumentOut.from_row(row) for row in page.rows]
    return page.to_page(items, lambda row: time_cursor(row.created_at, row.id))


async def get_document(
    session: AsyncSession, resource: AuthorizedResource, document_id: str
) -> DocumentDetailOut:
    """还没有可用版本时各项计数都是 0（删除记录除外：它跟着文档走）。"""
    row = await find_document(session, kb_id_of(resource), document_id)
    para, chunk = ParagraphTable, ChunkTable
    para_stmt = select(
        func.count(),
        func.count().filter(para.origin == ParagraphOrigin.EDITED.value),
        func.count().filter(para.origin == ParagraphOrigin.ADDED.value),
    ).where(para.document_id == row.id, para.doc_version == row.active_version)
    chunk_stmt = select(
        func.count().filter(chunk.source_type == ChunkSourceType.BODY.value),
        func.count().filter(chunk.source_type == ChunkSourceType.QUESTION.value),
    ).where(chunk.document_id == row.id, chunk.doc_version == row.active_version)
    paragraphs, edited, added = (await session.execute(para_stmt)).one()
    bodies, questions = (await session.execute(chunk_stmt)).one()
    return DocumentDetailOut(
        **DocumentOut.fields_of(row),
        parse_report=dict(row.parse_report or {}),
        paragraph_count=int(paragraphs),
        chunk_count=int(bodies),
        question_count=int(questions),
        edited_paragraph_count=int(edited),
        added_paragraph_count=int(added),
        removed_paragraph_count=len(row.removed_paragraph_shas or ()),
    )
