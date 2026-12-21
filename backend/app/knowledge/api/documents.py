"""文档接口（K2）：直传上传、完成上传、列表、详情、段落、重试、重建、启停、删除。

路径相对 /api/admin/v1/knowledge-bases。读接口要 view，写接口要 edit（守卫见 api/bases.py）。
别的知识库的文档、不是合法 UUID 的 document_id，都是 404 DOCUMENT_NOT_FOUND。
"""

from __future__ import annotations

from http import HTTPStatus
from typing import Annotated

from fastapi import APIRouter, Body, Query, Response

from app.core.pagination import CursorPage
from app.iam.deps import DbSessionDep
from app.knowledge import documents_service
from app.knowledge.api.bases import (
    DEFAULT_PAGE_LIMIT,
    EditableKb,
    NameQuery,
    PageCursor,
    PageLimit,
    ViewableKb,
)
from app.knowledge.bases_service import KnowledgeContextDep
from app.knowledge.deps import ObjectStorageDep, TaskQueueDep
from app.knowledge.enums import DocumentStatus
from app.knowledge.schemas.bases import ReindexIn
from app.knowledge.schemas.documents import (
    DocumentDetailOut,
    DocumentOut,
    DocumentUpdateIn,
    ParagraphOut,
    UploadCreatedOut,
    UploadCreateIn,
)

DOCUMENTS_PATH = "/{kb_id}/documents"
DOCUMENT_PATH = "/{kb_id}/documents/{document_id}"

router = APIRouter()


@router.post(
    f"{DOCUMENTS_PATH}/uploads", response_model=UploadCreatedOut, status_code=HTTPStatus.CREATED
)
async def create_upload_endpoint(
    kb_id: str,
    data: UploadCreateIn,
    *,
    kb: EditableKb,
    ctx: KnowledgeContextDep,
    storage: ObjectStorageDep,
) -> UploadCreatedOut:
    """建上传中的文档并返回直传表单；同库已有相同 sha256 的文档时 409，detail 带它的 id。"""
    return await documents_service.create_upload(ctx, kb, data, storage=storage)


@router.post(f"{DOCUMENT_PATH}/complete", response_model=DocumentOut)
async def complete_upload_endpoint(
    kb_id: str,
    document_id: str,
    *,
    kb: EditableKb,
    ctx: KnowledgeContextDep,
    storage: ObjectStorageDep,
    queue: TaskQueueDep,
) -> DocumentOut:
    """对象不存在或大小不符时 409 UPLOAD_INCOMPLETE。"""
    return await documents_service.complete_upload(
        ctx, kb, document_id, storage=storage, queue=queue
    )


@router.get(DOCUMENTS_PATH, response_model=CursorPage[DocumentOut])
async def list_documents_endpoint(
    kb_id: str,
    *,
    kb: ViewableKb,
    session: DbSessionDep,
    status: Annotated[DocumentStatus | None, Query()] = None,
    q: NameQuery = None,
    cursor: PageCursor = None,
    limit: PageLimit = DEFAULT_PAGE_LIMIT,
) -> CursorPage[DocumentOut]:
    """按上传时间倒序；q 按文件名包含匹配。"""
    return await documents_service.list_documents(
        session, kb, status=status, q=q, cursor=cursor, limit=limit
    )


@router.get(DOCUMENT_PATH, response_model=DocumentDetailOut)
async def get_document_endpoint(
    kb_id: str, document_id: str, *, kb: ViewableKb, session: DbSessionDep
) -> DocumentDetailOut:
    return await documents_service.get_document(session, kb, document_id)


@router.patch(DOCUMENT_PATH, response_model=DocumentOut)
async def update_document_endpoint(
    kb_id: str,
    document_id: str,
    data: DocumentUpdateIn,
    *,
    kb: EditableKb,
    ctx: KnowledgeContextDep,
) -> DocumentOut:
    return await documents_service.update_document_meta(ctx, kb, document_id, data)


@router.get(f"{DOCUMENT_PATH}/paragraphs", response_model=CursorPage[ParagraphOut])
async def list_paragraphs_endpoint(
    kb_id: str,
    document_id: str,
    *,
    kb: ViewableKb,
    session: DbSessionDep,
    cursor: PageCursor = None,
    limit: PageLimit = DEFAULT_PAGE_LIMIT,
) -> CursorPage[ParagraphOut]:
    """正在提供检索的版本的段落，按文档内顺序。"""
    return await documents_service.list_paragraphs(
        session, kb, document_id, cursor=cursor, limit=limit
    )


@router.post(f"{DOCUMENT_PATH}/retry", response_model=DocumentOut)
async def retry_document_endpoint(
    kb_id: str,
    document_id: str,
    *,
    kb: EditableKb,
    ctx: KnowledgeContextDep,
    queue: TaskQueueDep,
) -> DocumentOut:
    """只有失败的文档可以重试，否则 409 DOCUMENT_STATE_CONFLICT。"""
    return await documents_service.retry_document(ctx, kb, document_id, queue=queue)


@router.post(f"{DOCUMENT_PATH}/reindex", response_model=DocumentOut)
async def reindex_document_endpoint(
    kb_id: str,
    document_id: str,
    data: Annotated[ReindexIn | None, Body()] = None,
    *,
    kb: EditableKb,
    ctx: KnowledgeContextDep,
    queue: TaskQueueDep,
) -> DocumentOut:
    """只有已就绪的文档可以重建；不带请求体等于 reparse=false。"""
    reparse = data.reparse if data is not None else False
    return await documents_service.reindex_document(
        ctx, kb, document_id, reparse=reparse, queue=queue
    )


@router.post(f"{DOCUMENT_PATH}/enable", response_model=DocumentOut)
async def enable_document_endpoint(
    kb_id: str, document_id: str, *, kb: EditableKb, ctx: KnowledgeContextDep
) -> DocumentOut:
    return await documents_service.set_document_enabled(ctx, kb, document_id, enabled=True)


@router.post(f"{DOCUMENT_PATH}/disable", response_model=DocumentOut)
async def disable_document_endpoint(
    kb_id: str, document_id: str, *, kb: EditableKb, ctx: KnowledgeContextDep
) -> DocumentOut:
    return await documents_service.set_document_enabled(ctx, kb, document_id, enabled=False)


@router.delete(DOCUMENT_PATH, status_code=HTTPStatus.ACCEPTED, response_class=Response)
async def delete_document_endpoint(
    kb_id: str,
    document_id: str,
    *,
    kb: EditableKb,
    ctx: KnowledgeContextDep,
    queue: TaskQueueDep,
) -> Response:
    """后台清理分块、向量和对象；接受之后检索就不再返回这个文档。"""
    await documents_service.delete_document(ctx, kb, document_id, queue=queue)
    return Response(status_code=HTTPStatus.ACCEPTED)
