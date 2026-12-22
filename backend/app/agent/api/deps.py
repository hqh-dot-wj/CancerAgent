"""智能体接口共用的守卫与参数（docs/design/agent-v1.md 第 8 节）。

守卫：列表只要求登录，按可见范围过滤；新建要 agent.create；其余按智能体的资源动作：
一个动作也没有 404，缺所需动作 403（并记拒绝审计）。路径里的 agent_id 不是合法 UUID 时也是 404。
详情的基本信息有任一动作就给：只有 agent.manage_any 的人也要能打开详情页去授权、删除。
"""

from __future__ import annotations

from http import HTTPStatus
from typing import Annotated, Any

from fastapi import Depends, Header, Query, Request

from app.agent.schemas import GraphInvalidProblem
from app.core.idempotency import IdempotencyStore
from app.iam.deps import require_permission
from app.iam.permissions import ResourceType
from app.iam.resource_deps import (
    AuthorizedResource,
    require_listed_resource,
    require_resource,
)

DEFAULT_PAGE_LIMIT = 20
MAX_PAGE_LIMIT = 100
QUERY_MAX_LENGTH = 128

_AGENT = ResourceType.AGENT
create_guard = require_permission("agent.create")
listed_guard = require_listed_resource(_AGENT, "agent_id")
view_guard = require_resource(_AGENT, "agent_id", "view")
edit_guard = require_resource(_AGENT, "agent_id", "edit")
publish_guard = require_resource(_AGENT, "agent_id", "publish")
delete_guard = require_resource(_AGENT, "agent_id", "delete")
use_guard = require_resource(_AGENT, "agent_id", "use")

ListedAgent = Annotated[AuthorizedResource, Depends(listed_guard)]
ViewableAgent = Annotated[AuthorizedResource, Depends(view_guard)]
EditableAgent = Annotated[AuthorizedResource, Depends(edit_guard)]
PublishableAgent = Annotated[AuthorizedResource, Depends(publish_guard)]
DeletableAgent = Annotated[AuthorizedResource, Depends(delete_guard)]
UsableAgent = Annotated[AuthorizedResource, Depends(use_guard)]

IfMatchHeader = Annotated[str | None, Header(alias="If-Match")]
PageCursor = Annotated[str | None, Query()]
PageLimit = Annotated[int, Query(ge=1, le=MAX_PAGE_LIMIT)]
NameQuery = Annotated[str | None, Query(max_length=QUERY_MAX_LENGTH)]

# 声明进 OpenAPI，前端据此拿到 issues 的类型（problemIssues）
GRAPH_INVALID_RESPONSES: dict[int | str, dict[str, Any]] = {
    HTTPStatus.BAD_REQUEST: {"model": GraphInvalidProblem, "description": "图有 error 级的问题"}
}


def idempotency_of(request: Request) -> IdempotencyStore | None:
    """应用上的幂等存储（RedisManager.idempotency）；没有 Redis 时不做幂等，照常新建。"""
    redis = getattr(request.app.state, "redis", None)
    store = getattr(redis, "idempotency", None)
    return store if isinstance(store, IdempotencyStore) else None
