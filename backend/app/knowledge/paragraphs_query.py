"""文档段落列表：正在提供检索的版本的段落，按文档内顺序的位置游标翻页。"""

from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.pagination import (
    CursorPage,
    CursorPayload,
    capped_count,
    decode_cursor,
    encode_cursor,
)
from app.iam.resource_deps import AuthorizedResource
from app.knowledge.bases_service import kb_id_of
from app.knowledge.documents_service import find_document
from app.knowledge.enums import ChunkSourceType
from app.knowledge.paging import invalid_cursor
from app.knowledge.schemas.documents import ParagraphOut
from app.knowledge.tables import ChunkTable, ParagraphTable

__all__ = ["list_paragraphs"]


def _position_cursor(row: ParagraphTable) -> str:
    return encode_cursor(CursorPayload(sort_value=str(row.position), id=str(row.id)))


def _position_after(cursor: str) -> int:
    try:
        return int(decode_cursor(cursor).sort_value)
    except ValueError as exc:
        raise invalid_cursor() from exc


async def list_paragraphs(
    session: AsyncSession,
    resource: AuthorizedResource,
    document_id: str,
    *,
    cursor: str | None,
    limit: int,
) -> CursorPage[ParagraphOut]:
    """正在提供检索的版本的段落，按文档内顺序（position 在一个版本内唯一）。"""
    row = await find_document(session, kb_id_of(resource), document_id)
    table = ParagraphTable
    conditions = [table.document_id == row.id, table.doc_version == row.active_version]
    total, capped = await capped_count(session, select(table.id).where(*conditions))
    stmt = select(table).where(*conditions)
    if cursor is not None:
        stmt = stmt.where(table.position > _position_after(cursor))
    stmt = stmt.order_by(table.position).limit(limit + 1)
    rows = list((await session.execute(stmt)).scalars().all())
    page = rows[:limit]
    has_more = len(rows) > limit
    q_counts: dict[uuid.UUID, int] = {}
    if page:
        q_stmt = (
            select(ChunkTable.paragraph_id, func.count())
            .where(
                ChunkTable.paragraph_id.in_([item.id for item in page]),
                ChunkTable.source_type == ChunkSourceType.QUESTION.value,
            )
            .group_by(ChunkTable.paragraph_id)
        )
        q_rows = (await session.execute(q_stmt)).all()
        q_counts = {pid: int(cnt) for pid, cnt in q_rows}
    return CursorPage(
        items=[
            ParagraphOut.from_row(paragraph, question_count=q_counts.get(paragraph.id, 0))
            for paragraph in page
        ],
        next_cursor=_position_cursor(page[-1]) if has_more else None,
        has_more=has_more,
        total=total,
        total_capped=capped,
    )
