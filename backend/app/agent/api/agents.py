"""智能体的增删改查（docs/design/agent-v1.md 第 8、12.1、12.6、12.7 节），
以及子流程、智能体工具用的输入输出（第 28.4 节）。

路径相对 /api/admin/v1/agents。业务在 app/agent/agents_service.py、app/agent/io_schema.py。
"""

from __future__ import annotations

from http import HTTPStatus
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, Response

from app.agent import agents_service, io_schema
from app.agent.agents_service import AgentContextDep
from app.agent.api.deps import (
    DEFAULT_PAGE_LIMIT,
    DeletableAgent,
    EditableAgent,
    ListedAgent,
    NameQuery,
    PageCursor,
    PageLimit,
    UsableAgent,
    create_guard,
    idempotency_of,
)
from app.agent.enums import AgentKind
from app.agent.repo import AgentFilters
from app.agent.schemas import AgentCreateIn, AgentIoOut, AgentListItem, AgentOut, AgentUpdateIn
from app.core.pagination import CursorPage
from app.iam.deps import PrincipalDep

IDEMPOTENCY_HEADER = "Idempotency-Key"

# 集合接口的路径是空串，前缀在 include 时给（同 app/knowledge/api/bases.py）
COLLECTION_PATH = ""

router = APIRouter()


@router.get(COLLECTION_PATH, response_model=CursorPage[AgentListItem])
async def list_agents_endpoint(
    *,
    principal: PrincipalDep,
    ctx: AgentContextDep,
    q: NameQuery = None,
    kind: Annotated[AgentKind | None, Query()] = None,
    action: Annotated[Literal["use"] | None, Query()] = None,
    published: Annotated[bool | None, Query()] = None,
    cursor: PageCursor = None,
    limit: PageLimit = DEFAULT_PAGE_LIMIT,
) -> CursorPage[AgentListItem]:
    """q 按名称包含匹配；action=use 只列自己能用的；published=true 只列有当前版本的。"""
    filters = AgentFilters(q=q, kind=kind, published=published)
    return await agents_service.list_agents(ctx, filters, action=action, cursor=cursor, limit=limit)


@router.post(
    COLLECTION_PATH,
    response_model=AgentOut,
    status_code=HTTPStatus.CREATED,
    dependencies=[Depends(create_guard)],
)
async def create_agent_endpoint(
    data: AgentCreateIn, request: Request, *, principal: PrincipalDep, ctx: AgentContextDep
) -> AgentOut:
    """新建人是所有者，草稿是第 2.9 节的默认草稿；支持 Idempotency-Key。

    请求头从 request 里读、不声明成参数：声明了会改动导出的接口契约。
    """
    return await agents_service.create_agent(
        ctx,
        data,
        idempotency=idempotency_of(request),
        idempotency_key=request.headers.get(IDEMPOTENCY_HEADER),
    )


@router.get("/{agent_id}", response_model=AgentOut)
async def get_agent_endpoint(
    agent_id: str, *, agent: ListedAgent, ctx: AgentContextDep
) -> AgentOut:
    """基本信息，有任一动作就给；草稿、版本要 view。"""
    return await agents_service.get_agent(ctx, agent)


@router.patch("/{agent_id}", response_model=AgentOut)
async def update_agent_endpoint(
    agent_id: str, data: AgentUpdateIn, *, agent: EditableAgent, ctx: AgentContextDep
) -> AgentOut:
    return await agents_service.update_agent(ctx, agent, data)


@router.delete("/{agent_id}", status_code=HTTPStatus.NO_CONTENT, response_class=Response)
async def delete_agent_endpoint(
    agent_id: str, *, agent: DeletableAgent, ctx: AgentContextDep
) -> Response:
    """软删除：之后所有接口返回 404，版本和运行保留到清理任务删掉为止。"""
    await agents_service.delete_agent(ctx, agent)
    return Response(status_code=HTTPStatus.NO_CONTENT)


@router.get("/{agent_id}/io-schema", response_model=AgentIoOut)
async def get_agent_io_endpoint(
    agent_id: str, *, agent: UsableAgent, ctx: AgentContextDep
) -> AgentIoOut:
    """当前版本的输入输出；没有当前版本 409 AGENT_NOT_PUBLISHED。"""
    return await io_schema.get_io_schema(ctx, agent)
