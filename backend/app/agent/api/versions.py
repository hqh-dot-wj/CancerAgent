"""发布、版本、回滚、覆盖草稿（docs/design/agent-v1.md 第 8、12.3–12.5 节）。

路径相对 /api/admin/v1/agents。业务在 app/agent/versions.py。
"""

from __future__ import annotations

from http import HTTPStatus

from fastapi import APIRouter, Response

from app.agent import versions
from app.agent.agents_service import AgentContextDep
from app.agent.api.deps import (
    DEFAULT_PAGE_LIMIT,
    GRAPH_INVALID_RESPONSES,
    EditableAgent,
    IfMatchHeader,
    PageCursor,
    PageLimit,
    PublishableAgent,
    ViewableAgent,
)
from app.agent.drafts import draft_etag
from app.agent.schemas import (
    AgentOut,
    AgentVersionDetailOut,
    AgentVersionOut,
    DraftOut,
    PublishIn,
    RollbackIn,
)
from app.core.pagination import CursorPage

ETAG_HEADER = "ETag"

router = APIRouter()


@router.post(
    "/{agent_id}/publish",
    response_model=AgentVersionOut,
    status_code=HTTPStatus.CREATED,
    responses=GRAPH_INVALID_RESPONSES,
)
async def publish_endpoint(
    agent_id: str,
    data: PublishIn,
    *,
    agent: PublishableAgent,
    ctx: AgentContextDep,
    if_match: IfMatchHeader = None,
) -> AgentVersionOut:
    """If-Match 是草稿的；有 error 级问题返回 400 GRAPH_INVALID，带 issues。"""
    return await versions.publish(ctx, agent, data, if_match)


@router.get("/{agent_id}/versions", response_model=CursorPage[AgentVersionOut])
async def list_versions_endpoint(
    agent_id: str,
    *,
    agent: ViewableAgent,
    ctx: AgentContextDep,
    cursor: PageCursor = None,
    limit: PageLimit = DEFAULT_PAGE_LIMIT,
) -> CursorPage[AgentVersionOut]:
    """新的在前。"""
    return await versions.list_versions(ctx, agent, cursor=cursor, limit=limit)


@router.get("/{agent_id}/versions/{version_id}", response_model=AgentVersionDetailOut)
async def get_version_endpoint(
    agent_id: str, version_id: str, *, agent: ViewableAgent, ctx: AgentContextDep
) -> AgentVersionDetailOut:
    return await versions.get_version_detail(ctx, agent, version_id)


@router.post("/{agent_id}/rollback", response_model=AgentOut, responses=GRAPH_INVALID_RESPONSES)
async def rollback_endpoint(
    agent_id: str, data: RollbackIn, *, agent: PublishableAgent, ctx: AgentContextDep
) -> AgentOut:
    """只切换当前版本，不动草稿；目标版本的资源检查不通过时返回 400 GRAPH_INVALID。"""
    return await versions.rollback(ctx, agent, data)


@router.post("/{agent_id}/versions/{version_id}/restore-draft", response_model=DraftOut)
async def restore_draft_endpoint(
    agent_id: str,
    version_id: str,
    response: Response,
    *,
    agent: EditableAgent,
    ctx: AgentContextDep,
    if_match: IfMatchHeader = None,
) -> DraftOut:
    """用这个版本覆盖草稿，revision 加 1；响应头带新的 ETag。"""
    out = await versions.restore_draft(ctx, agent, version_id, if_match)
    response.headers[ETAG_HEADER] = draft_etag(out.revision)
    return out
