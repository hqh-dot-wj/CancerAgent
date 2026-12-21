"""零命中与低分待优化问题回流池 HTTP 接口（docs/design/knowledge-v2.md 第 2.4 节）。

路径相对 /api/admin/v1/knowledge-bases。列表要 view，登记、变更状态、删除要 edit。
"""

from __future__ import annotations

from http import HTTPStatus
from typing import Annotated

from fastapi import APIRouter, Query

from app.core.pagination import CursorPage
from app.iam.deps import DbSessionDep
from app.knowledge import missed_service
from app.knowledge.api.bases import (
    DEFAULT_PAGE_LIMIT,
    EditableKb,
    PageCursor,
    PageLimit,
    ViewableKb,
)
from app.knowledge.bases_service import KnowledgeContextDep
from app.knowledge.enums import MissedQueryStatus
from app.knowledge.schemas.missed import (
    MissedQueryOut,
    MissedQueryRecordIn,
    MissedQueryUpdateIn,
)

MISSED_PATH = "/{kb_id}/missed-queries"

router = APIRouter()


@router.get(MISSED_PATH, response_model=CursorPage[MissedQueryOut])
async def list_missed_queries_endpoint(
    kb_id: str,
    *,
    kb: ViewableKb,
    session: DbSessionDep,
    status: Annotated[MissedQueryStatus | None, Query()] = None,
    cursor: PageCursor = None,
    limit: PageLimit = DEFAULT_PAGE_LIMIT,
) -> CursorPage[MissedQueryOut]:
    return await missed_service.list_missed_queries(
        session, kb, status=status, cursor=cursor, limit=limit
    )


@router.post(MISSED_PATH, response_model=MissedQueryOut, status_code=HTTPStatus.CREATED)
async def record_missed_query_endpoint(
    kb_id: str,
    data: MissedQueryRecordIn,
    *,
    kb: EditableKb,
    ctx: KnowledgeContextDep,
) -> MissedQueryOut:
    return await missed_service.record_missed_query(ctx, kb, data)


@router.patch(f"{MISSED_PATH}/{{item_id}}", response_model=MissedQueryOut)
async def update_missed_query_endpoint(
    kb_id: str,
    item_id: str,
    data: MissedQueryUpdateIn,
    *,
    kb: EditableKb,
    ctx: KnowledgeContextDep,
) -> MissedQueryOut:
    return await missed_service.update_missed_query_status(ctx, kb, item_id, data.status)


@router.delete(f"{MISSED_PATH}/{{item_id}}", status_code=HTTPStatus.NO_CONTENT)
async def delete_missed_query_endpoint(
    kb_id: str,
    item_id: str,
    *,
    kb: EditableKb,
    ctx: KnowledgeContextDep,
) -> None:
    await missed_service.delete_missed_query(ctx, kb, item_id)
