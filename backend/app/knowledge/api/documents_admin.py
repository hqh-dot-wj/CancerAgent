"""文档管理的新接口（knowledge-admin-v2.md 第 3.2、3.3 节）：批量操作、下载链接、分块列表。

路径相对 /api/admin/v1/knowledge-bases。批量要 edit；下载、分块要 view。下载原文件是数据外带，
记审计 knowledge.document.download；批量只记一条 knowledge.document.batch。
实现在 documents_batch.py、documents_files.py。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query

from app.core.pagination import CursorPage
from app.iam.deps import DbSessionDep
from app.knowledge import documents_batch, documents_files
from app.knowledge.api.bases import (
    DEFAULT_PAGE_LIMIT,
    EditableKb,
    PageCursor,
    PageLimit,
    ViewableKb,
)
from app.knowledge.bases_service import KnowledgeContextDep
from app.knowledge.deps import ObjectStorageDep, TaskQueueDep
from app.knowledge.schemas.documents_admin import (
    ChunkOut,
    DocumentBatchIn,
    DocumentBatchOut,
    DownloadLinkOut,
)

DOCUMENTS_PATH = "/{kb_id}/documents"
DOCUMENT_PATH = "/{kb_id}/documents/{document_id}"
PARAGRAPH_ID_MAX_LENGTH = 64

router = APIRouter()


@router.post(f"{DOCUMENTS_PATH}/batch", response_model=DocumentBatchOut)
async def batch_documents_endpoint(
    kb_id: str,
    data: DocumentBatchIn,
    *,
    kb: EditableKb,
    ctx: KnowledgeContextDep,
    queue: TaskQueueDep,
) -> DocumentBatchOut:
    """一次最多 100 份；单个文档不满足条件时记进 failed，不让整批失败。"""
    return await documents_batch.batch_documents(ctx, kb, data, queue=queue)


@router.get(f"{DOCUMENT_PATH}/download", response_model=DownloadLinkOut)
async def download_document_endpoint(
    kb_id: str,
    document_id: str,
    *,
    kb: ViewableKb,
    ctx: KnowledgeContextDep,
    storage: ObjectStorageDep,
) -> DownloadLinkOut:
    """上传中、删除中的文档 409 DOCUMENT_STATE_CONFLICT。"""
    return await documents_files.document_download_link(ctx, kb, document_id, storage=storage)


@router.get(f"{DOCUMENT_PATH}/chunks", response_model=CursorPage[ChunkOut])
async def list_chunks_endpoint(
    kb_id: str,
    document_id: str,
    *,
    kb: ViewableKb,
    session: DbSessionDep,
    paragraph_id: Annotated[str | None, Query(max_length=PARAGRAPH_ID_MAX_LENGTH)] = None,
    cursor: PageCursor = None,
    limit: PageLimit = DEFAULT_PAGE_LIMIT,
) -> CursorPage[ChunkOut]:
    """在线版本的分块，按位置排序；paragraph_id 只看一个段落的。"""
    return await documents_files.list_chunks(
        session, kb, document_id, paragraph_id=paragraph_id, cursor=cursor, limit=limit
    )
