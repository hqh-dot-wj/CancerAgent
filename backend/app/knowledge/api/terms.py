"""术语接口（K2）：列表、批量新增、删除。

路径相对 /api/admin/v1/knowledge-bases。列表要 view，增删要 edit（守卫见 api/bases.py）。
"""

from __future__ import annotations

from http import HTTPStatus

from fastapi import APIRouter

from app.core.pagination import CursorPage
from app.iam.deps import DbSessionDep
from app.knowledge import terms_service
from app.knowledge.api.bases import (
    DEFAULT_PAGE_LIMIT,
    EditableKb,
    NameQuery,
    PageCursor,
    PageLimit,
    ViewableKb,
)
from app.knowledge.bases_service import KnowledgeContextDep
from app.knowledge.deps import TaskQueueDep
from app.knowledge.schemas.terms import TermOut, TermsAddIn, TermUpdateIn

TERMS_PATH = "/{kb_id}/terms"

router = APIRouter()


@router.get(TERMS_PATH, response_model=CursorPage[TermOut])
async def list_terms_endpoint(
    kb_id: str,
    *,
    kb: ViewableKb,
    session: DbSessionDep,
    q: NameQuery = None,
    cursor: PageCursor = None,
    limit: PageLimit = DEFAULT_PAGE_LIMIT,
) -> CursorPage[TermOut]:
    """q 按 fold 包含匹配主词或任一同义词（knowledge-admin-v2.md 第 3.4 节）。"""
    return await terms_service.list_terms(session, kb, q=q, cursor=cursor, limit=limit)


@router.post(TERMS_PATH, response_model=list[TermOut])
async def add_terms_endpoint(
    kb_id: str,
    data: TermsAddIn,
    *,
    kb: EditableKb,
    ctx: KnowledgeContextDep,
    queue: TaskQueueDep,
) -> list[TermOut]:
    """返回新增的项，已有的跳过；有一个不合法就整批 400 TERM_INVALID。"""
    return await terms_service.add_terms(
        ctx, kb, data.terms, extra_synonyms=data.synonyms, queue=queue
    )


@router.patch(f"{TERMS_PATH}/{{term_id}}", response_model=TermOut)
async def update_term_endpoint(
    kb_id: str,
    term_id: str,
    data: TermUpdateIn,
    *,
    kb: EditableKb,
    ctx: KnowledgeContextDep,
    queue: TaskQueueDep,
) -> TermOut:
    return await terms_service.update_term(ctx, kb, term_id, data.synonyms, queue=queue)


@router.delete(f"{TERMS_PATH}/{{term_id}}", status_code=HTTPStatus.NO_CONTENT)
async def remove_term_endpoint(
    kb_id: str,
    term_id: str,
    *,
    kb: EditableKb,
    ctx: KnowledgeContextDep,
    queue: TaskQueueDep,
) -> None:
    await terms_service.remove_term(ctx, kb, term_id, queue=queue)
