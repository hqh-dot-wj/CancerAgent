"""工具中心接口共用的守卫、请求头、分页参数与错误声明（docs/design/toolhub-v1.md 第 9.2 节）。

守卫：
- 工具和白名单：读要 tool.read，写要 tool.manage；写接口在装饰器里也挂守卫，装饰器依赖最先执行，
  未授权的请求不会先开数据库会话；
- 仓库：读要 tool.read，安装、升级、切换版本、立即同步要 tool.install（store-v1.md 7.7）；
- GET /tools：不带 action=use 时要 tool.read；带了只要求登录，列表只留能用的（画布、绑定弹窗用）；
- GET /tools/{tool_id}/operations：有 tool.read，或对这个工具有 use；
- 绑定、HTTP 凭据、目标检查：读要智能体的 view，写要 edit（新建绑定另在服务层查对工具的 use）。
  一个动作也没有 404，缺所需动作 403（并记拒绝审计）。
"""

from __future__ import annotations

from dataclasses import dataclass
from http import HTTPStatus
from typing import Annotated, Any, Literal

from fastapi import Depends, Header, Query, Request

from app.core.errors import ProblemDetail
from app.iam.deps import (
    AuditSinkDep,
    IamStoreDep,
    PrincipalDep,
    record_denial,
    register_guard,
    require_permission,
)
from app.iam.errors import forbidden
from app.iam.permissions import ResourceType
from app.iam.principal import Principal
from app.iam.resource_deps import AuthorizedResource, require_resource
from app.iam.resources import BoundResourcesDep
from app.toolhub.schemas.common import ToolhubInUseProblem

TOOL_READ = "tool.read"
TOOL_MANAGE = "tool.manage"
TOOL_INSTALL = "tool.install"
PERMISSION_DENIED = "PERMISSION_DENIED"

DEFAULT_PAGE_LIMIT = 20
MAX_PAGE_LIMIT = 100
QUERY_MAX_LENGTH = 128

read_guard = require_permission(TOOL_READ)
manage_guard = require_permission(TOOL_MANAGE)
install_guard = require_permission(TOOL_INSTALL)
ToolReader = Annotated[Principal, Depends(read_guard)]
ToolManager = Annotated[Principal, Depends(manage_guard)]
ToolInstaller = Annotated[Principal, Depends(install_guard)]

_AGENT = ResourceType.AGENT
agent_view_guard = require_resource(_AGENT, "agent_id", "view")
agent_edit_guard = require_resource(_AGENT, "agent_id", "edit")
ViewableAgent = Annotated[AuthorizedResource, Depends(agent_view_guard)]
EditableAgent = Annotated[AuthorizedResource, Depends(agent_edit_guard)]

UseAction = Literal["use"]
# 工具列表的守卫标签：不带 action 时同 read_guard，带 action=use 时只要求登录
LIST_GUARD_LABEL = f"permission:{TOOL_READ}|action=use"
# 可调用操作的守卫标签：tool.read，或对这个工具有 use
OPERATIONS_GUARD_LABEL = f"permission:{TOOL_READ}|resource:{ResourceType.TOOL.value}:use"

IfMatchHeader = Annotated[
    str | None,
    Header(alias="If-Match", description="上次拿到的 etag；不带 428，和当前的不一致 412"),
]
IdempotencyKeyHeader = Annotated[
    str | None,
    Header(
        alias="Idempotency-Key",
        description="同一个人、同样的请求体只建一次，重复请求回放第一次的结果",
    ),
]
NameQuery = Annotated[str | None, Query(max_length=QUERY_MAX_LENGTH)]
PageCursor = Annotated[str | None, Query()]
PageLimit = Annotated[int, Query(ge=1, le=MAX_PAGE_LIMIT)]


@dataclass(frozen=True, slots=True)
class ToolListAccess:
    """工具列表的调用人和口径：action 为 use 时只列能用的、每项只有 ToolUsableItem 的字段。"""

    principal: Principal
    action: UseAction | None


async def _resolve_list_access(
    request: Request,
    principal: PrincipalDep,
    audit: AuditSinkDep,
    action: Annotated[UseAction | None, Query()] = None,
) -> ToolListAccess:
    """被授了智能体编辑权的人不一定有 tool.read：带 action=use 时只要求登录，
    返回的只是他能用的、不含服务地址和凭据提示的字段；不带时照旧要 tool.read。
    """
    if action is None and not principal.has(TOOL_READ):
        await record_denial(
            request,
            audit,
            principal,
            error_code=PERMISSION_DENIED,
            summary={"permission": TOOL_READ},
        )
        raise forbidden()
    return ToolListAccess(principal=principal, action=action)


list_guard = register_guard(_resolve_list_access, LIST_GUARD_LABEL)
ToolListAccessDep = Annotated[ToolListAccess, Depends(list_guard)]

_tool_use_guard = require_resource(ResourceType.TOOL, "tool_id", "use")


async def _authorize_operations(
    request: Request,
    *,
    principal: PrincipalDep,
    resources: BoundResourcesDep,
    store: IamStoreDep,
    audit: AuditSinkDep,
) -> Principal:
    """有 tool.read 的直接放行，工具不存在由服务层报 404 TOOL_NOT_FOUND；
    否则按工具的资源守卫要 use：一个动作也没有 404，缺 use 403。
    """
    if not principal.has(TOOL_READ):
        await _tool_use_guard(
            request, principal=principal, resources=resources, store=store, audit=audit
        )
    return principal


operations_guard = register_guard(_authorize_operations, OPERATIONS_GUARD_LABEL)
OperationsReader = Annotated[Principal, Depends(operations_guard)]


ResponsesSpec = dict[int | str, dict[str, Any]]


def problem(
    status: HTTPStatus, *codes: str, model: type[ProblemDetail] = ProblemDetail
) -> ResponsesSpec:
    """把一个状态码可能返回的错误码声明进 OpenAPI（problem+json），多个状态码用 | 合并。"""
    return {status: {"model": model, "description": "、".join(codes)}}


def in_use(*codes: str) -> ResponsesSpec:
    """409 里有带 references 的 *_IN_USE 时用它，前端据此拿到 references 的类型。"""
    return problem(HTTPStatus.CONFLICT, *codes, model=ToolhubInUseProblem)


# 修改接口都带 If-Match（core 的 assert_if_match）
PRECONDITION_RESPONSES: ResponsesSpec = problem(
    HTTPStatus.PRECONDITION_FAILED, "ETAG_MISMATCH"
) | problem(HTTPStatus.PRECONDITION_REQUIRED, "PRECONDITION_REQUIRED")
