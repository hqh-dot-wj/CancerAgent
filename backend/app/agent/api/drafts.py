"""草稿（docs/design/agent-v1.md 第 8、12.2 节）。

路径相对 /api/admin/v1/agents。读写都带 ETag：GET 的响应头给出，PUT 要求 If-Match。
业务在 app/agent/drafts.py。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Response

from app.agent import drafts
from app.agent.agents_service import AgentContextDep
from app.agent.api.deps import GRAPH_INVALID_RESPONSES, EditableAgent, IfMatchHeader, ViewableAgent
from app.agent.schemas import DraftIssuesOut, DraftOut, DraftPutIn, IssueScope, NodeRefsOut

ETAG_HEADER = "ETag"

router = APIRouter()


@router.get("/{agent_id}/draft", response_model=DraftOut)
async def get_draft_endpoint(
    agent_id: str, response: Response, *, agent: ViewableAgent, ctx: AgentContextDep
) -> DraftOut:
    out = await drafts.get_draft(ctx, agent)
    response.headers[ETAG_HEADER] = drafts.draft_etag(out.revision)
    return out


@router.put("/{agent_id}/draft", response_model=DraftOut, responses=GRAPH_INVALID_RESPONSES)
async def put_draft_endpoint(
    agent_id: str,
    data: DraftPutIn,
    response: Response,
    *,
    agent: EditableAgent,
    ctx: AgentContextDep,
    if_match: IfMatchHeader = None,
) -> DraftOut:
    """节点 id 重复、超过数量上限时返回 400 GRAPH_INVALID；其余问题随响应返回，不阻止保存。"""
    out = await drafts.save_draft(ctx, agent, data.graph, if_match)
    response.headers[ETAG_HEADER] = drafts.draft_etag(out.revision)
    return out


@router.get("/{agent_id}/draft/issues", response_model=DraftIssuesOut)
async def get_draft_issues_endpoint(
    agent_id: str,
    *,
    agent: EditableAgent,
    ctx: AgentContextDep,
    scope: Annotated[IssueScope, Query()] = IssueScope.DRAFT,
) -> DraftIssuesOut:
    """scope=publish 按发布的标准检查当前草稿，包括使用权；不改数据。发布弹窗打开时调。"""
    return await drafts.draft_issues(ctx, agent, scope)


@router.get("/{agent_id}/draft/nodes/{node_id}/refs", response_model=NodeRefsOut)
async def get_node_refs_endpoint(
    agent_id: str, node_id: str, *, agent: EditableAgent, ctx: AgentContextDep
) -> NodeRefsOut:
    """这个节点用到的变量，单节点试跑的表单按它生成；节点不在草稿里时 404 AGENT_NODE_NOT_FOUND。"""
    return await drafts.node_refs(ctx, agent, node_id)
