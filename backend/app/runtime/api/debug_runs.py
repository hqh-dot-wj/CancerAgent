"""调试运行（docs/design/agent-v1.md 第 8、17 节）。

路径相对 /api/admin/v1。要对智能体有 edit；列表只列自己的调试运行。
"""

from __future__ import annotations

import uuid
from http import HTTPStatus
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.agent.schemas import GraphInvalidProblem
from app.core.pagination import CursorPage
from app.iam.deps import PrincipalDep
from app.iam.permissions import ResourceType
from app.iam.resource_deps import AuthorizedResource, require_resource
from app.runtime import repo, service, views
from app.runtime.api.context import RunsContextDep, RuntimeDep
from app.runtime.schemas import DebugRunCreatedOut, DebugRunCreateIn, DebugRunListItem

DEFAULT_PAGE_LIMIT = 20
MAX_PAGE_LIMIT = 100

edit_guard = require_resource(ResourceType.AGENT, "agent_id", "edit")
EditableAgent = Annotated[AuthorizedResource, Depends(edit_guard)]

router = APIRouter()


@router.post(
    "/agents/{agent_id}/debug-runs",
    response_model=DebugRunCreatedOut,
    status_code=HTTPStatus.ACCEPTED,
    responses={
        HTTPStatus.BAD_REQUEST: {"model": GraphInvalidProblem, "description": "图有 error 级的问题"}
    },
)
async def create_debug_run_endpoint(
    agent_id: str,
    data: DebugRunCreateIn,
    *,
    agent: EditableAgent,
    principal: PrincipalDep,
    ctx: RunsContextDep,
    runtime: RuntimeDep,
) -> DebugRunCreatedOut:
    """draft_revision 不是最新的返回 412；同时跑的超过上限返回 429 DEBUG_RUN_LIMIT。"""
    # mode 不是 full 返回 400 DEBUG_MODE_UNSUPPORTED：单节点、从某节点重跑在 M2.2
    created = await service.start_debug_run(
        ctx.session, ctx.scope(), runtime, agent_id=agent.ref.resource_id, data=data
    )
    return DebugRunCreatedOut(
        run_id=str(created.run_id), debug_session_id=str(created.debug_session_id)
    )


@router.get("/agents/{agent_id}/debug-runs", response_model=CursorPage[DebugRunListItem])
async def list_debug_runs_endpoint(
    agent_id: str,
    *,
    agent: EditableAgent,
    principal: PrincipalDep,
    debug_session_id: Annotated[str | None, Query()] = None,
    cursor: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_LIMIT)] = DEFAULT_PAGE_LIMIT,
    ctx: RunsContextDep,
) -> CursorPage[DebugRunListItem]:
    """自己的调试运行，新的在前。"""
    # debug_session_id 不是合法 UUID 时返回空页
    session_id = repo.parse_uuid(debug_session_id)
    if debug_session_id is not None and session_id is None:
        return CursorPage[DebugRunListItem](items=[], total=0)
    page = await repo.list_debug_runs(
        ctx.session,
        agent_id=uuid.UUID(agent.ref.resource_id),
        user_id=principal.user_id,
        debug_session_id=session_id,
        cursor=cursor,
        limit=limit,
    )
    rows = page.rows
    return CursorPage[DebugRunListItem](
        items=[views.debug_run_item(row) for row in rows],
        next_cursor=repo.run_cursor(rows[-1]) if page.has_more and rows else None,
        has_more=page.has_more,
        total=page.total,
        total_capped=page.total_capped,
    )
