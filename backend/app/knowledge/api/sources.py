"""多源知识导入 HTTP 接口：FAQ 问答表结构化直导、受控网页 URL 导入与增量刷新。

路径相对 /api/admin/v1/knowledge-bases，均属写操作，要求 edit。
"""

from __future__ import annotations

from http import HTTPStatus

from fastapi import APIRouter

from app.knowledge import sources_service
from app.knowledge.api.bases import EditableKb
from app.knowledge.bases_service import KnowledgeContextDep
from app.knowledge.deps import ObjectStorageDep, TaskQueueDep, WebFetcherDep
from app.knowledge.schemas.documents import DocumentOut
from app.knowledge.schemas.sources import FaqImportIn, WebImportIn, WebRefreshOut

DOCUMENTS_PATH = "/{kb_id}/documents"

router = APIRouter()


@router.post(f"{DOCUMENTS_PATH}/faq", response_model=DocumentOut, status_code=HTTPStatus.CREATED)
async def import_faq_endpoint(
    kb_id: str,
    data: FaqImportIn,
    *,
    kb: EditableKb,
    ctx: KnowledgeContextDep,
    storage: ObjectStorageDep,
    queue: TaskQueueDep,
) -> DocumentOut:
    return await sources_service.import_faq(ctx, kb, data, storage=storage, queue=queue)


@router.post(f"{DOCUMENTS_PATH}/web", response_model=DocumentOut, status_code=HTTPStatus.CREATED)
async def import_web_endpoint(
    kb_id: str,
    data: WebImportIn,
    *,
    kb: EditableKb,
    ctx: KnowledgeContextDep,
    storage: ObjectStorageDep,
    fetcher: WebFetcherDep,
    queue: TaskQueueDep,
) -> DocumentOut:
    return await sources_service.import_web_page(
        ctx, kb, data, storage=storage, fetcher=fetcher, queue=queue
    )


@router.post(f"{DOCUMENTS_PATH}/{{document_id}}/refresh", response_model=WebRefreshOut)
async def refresh_web_endpoint(
    kb_id: str,
    document_id: str,
    *,
    kb: EditableKb,
    ctx: KnowledgeContextDep,
    storage: ObjectStorageDep,
    fetcher: WebFetcherDep,
    queue: TaskQueueDep,
) -> WebRefreshOut:
    return await sources_service.refresh_web_document(
        ctx, kb, document_id, storage=storage, fetcher=fetcher, queue=queue
    )
