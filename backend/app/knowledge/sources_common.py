"""多源导入（FAQ、网页）共用的部分：同库查重、带保存点的插入、文件名与 id 的处理。"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.storage import sanitize_filename
from app.knowledge.enums import DocumentStatus
from app.knowledge.errors import document_duplicate
from app.knowledge.tables import DocumentTable, KnowledgeBaseTable

__all__ = [
    "doc_uuid",
    "ensure_md_filename",
    "find_duplicate",
    "insert_doc_unique",
    "kb_ref_from",
]

_DELETING = DocumentStatus.DELETING.value


def ensure_md_filename(raw_name: str) -> str:
    cleaned = sanitize_filename(raw_name)
    lower = cleaned.lower()
    if lower.endswith((".md", ".markdown")):
        return cleaned
    return f"{cleaned}.md"


async def find_duplicate(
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


async def insert_doc_unique(session: AsyncSession, row: DocumentTable) -> None:
    try:
        async with session.begin_nested():
            session.add(row)
    except IntegrityError:
        dup = await find_duplicate(session, row.kb_id, row.sha256)
        if dup is not None:
            raise document_duplicate(str(dup)) from None
        raise


def kb_ref_from(kb: KnowledgeBaseTable) -> Any:
    from app.knowledge.bases_service import kb_ref

    return kb_ref(kb)


def doc_uuid(raw: str) -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except ValueError:
        from app.knowledge.errors import document_not_found

        raise document_not_found() from None
