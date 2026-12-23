"""智能体的工具绑定（docs/design/toolhub-v1.md 第 7、9.2 节「绑定」，agent-v1.md 第 8 节）。

路径相对 /api/admin/v1。读要智能体的 view，写要 edit；新建另要对工具有 use，由服务层查
（请求体里的 tool_id 绕不过去）。实现在 admin/bindings_service.py。
绑定和绑定的操作不属于路径里的智能体时一律 404 TOOL_BINDING_NOT_FOUND。
新建、修改的响应头带 ETag，和响应体的 etag 相同。
"""

from __future__ import annotations

from http import HTTPStatus

from fastapi import APIRouter, Request, Response

from app.iam.deps import PrincipalDep
from app.toolhub.admin import bindings_service
from app.toolhub.admin.context import ETAG_HEADER, AdminContextDep
from app.toolhub.api.deps import (
    PRECONDITION_RESPONSES,
    EditableAgent,
    IdempotencyKeyHeader,
    IfMatchHeader,
    ViewableAgent,
    in_use,
    problem,
)
from app.toolhub.schemas import ToolBindingCreateIn, ToolBindingOut, ToolBindingUpdateIn
from app.toolhub.schemas.functions import FunctionSchemaProblem

BINDINGS_PATH = "/agents/{agent_id}/tool-bindings"
BINDING_PATH = "/agents/{agent_id}/tool-bindings/{binding_id}"

router = APIRouter()

_NOT_FOUND = problem(HTTPStatus.NOT_FOUND, "TOOL_BINDING_NOT_FOUND")
# 凭据、操作、请求头名不合规（7.1）；per_binding 的函数工具、技能的配置不合 config_schema
# （executor-v1.md 10.4），FUNCTION_CONFIG_INVALID 带 issues
_INVALID = problem(
    HTTPStatus.BAD_REQUEST,
    "TOOL_OPERATIONS_REQUIRED",
    "TOOL_OPERATION_NOT_CALLABLE",
    "CREDENTIAL_MODE_MISMATCH",
    "CREDENTIAL_KIND_MISMATCH",
    "HEADER_NOT_ALLOWED",
    "FUNCTION_CONFIG_INVALID",
    "SECRET_TOO_SHORT",
    model=FunctionSchemaProblem,
)


@router.get(BINDINGS_PATH, response_model=list[ToolBindingOut])
async def list_bindings_endpoint(
    agent_id: str, *, agent: ViewableAgent, ctx: AdminContextDep
) -> list[ToolBindingOut]:
    """这个智能体的全部绑定（最多 20 个），每个带启用的操作和函数名，画布不用再逐个拉操作。"""
    return await bindings_service.list_agent_bindings(ctx, agent)


@router.post(
    BINDINGS_PATH,
    response_model=ToolBindingOut,
    status_code=HTTPStatus.CREATED,
    responses=_INVALID
    | problem(HTTPStatus.FORBIDDEN, "TOOL_NOT_USABLE")
    | problem(HTTPStatus.NOT_FOUND, "TOOL_NOT_FOUND")
    | problem(
        HTTPStatus.CONFLICT,
        "BINDING_ALIAS_DUPLICATE",
        "TOOL_DISABLED",
        "TOOL_BINDING_LIMIT",
        "TOOL_TYPE_MISMATCH",
    ),
)
async def create_binding_endpoint(
    agent_id: str,
    data: ToolBindingCreateIn,
    request: Request,
    *,
    agent: EditableAgent,
    principal: PrincipalDep,
    ctx: AdminContextDep,
    response: Response,
    idempotency_key: IdempotencyKeyHeader = None,
) -> ToolBindingOut:
    """工具要启用、对工具要有 use；alias 不填时按工具名生成，函数名按 7.2 生成后不再变。
    技能整体绑定，不选操作：带了 409 TOOL_TYPE_MISMATCH。"""
    out = await bindings_service.create_binding(ctx, agent, data, idempotency_key)
    response.headers[ETAG_HEADER] = out.etag
    return out


@router.patch(
    BINDING_PATH,
    response_model=ToolBindingOut,
    responses=_INVALID
    | _NOT_FOUND
    | in_use("TOOL_BINDING_IN_USE", "TOOL_TYPE_MISMATCH")
    | PRECONDITION_RESPONSES,
)
async def update_binding_endpoint(
    agent_id: str,
    binding_id: str,
    data: ToolBindingUpdateIn,
    *,
    agent: EditableAgent,
    principal: PrincipalDep,
    ctx: AdminContextDep,
    response: Response,
    if_match: IfMatchHeader = None,
) -> ToolBindingOut:
    """去掉线上版本的工具节点还在用的操作时 409 TOOL_BINDING_IN_USE（带 references）。"""
    out = await bindings_service.update_binding(ctx, agent, binding_id, data, if_match=if_match)
    response.headers[ETAG_HEADER] = out.etag
    return out


@router.delete(
    BINDING_PATH,
    status_code=HTTPStatus.NO_CONTENT,
    response_class=Response,
    responses=_NOT_FOUND | in_use("TOOL_BINDING_IN_USE"),
)
async def delete_binding_endpoint(
    agent_id: str,
    binding_id: str,
    *,
    agent: EditableAgent,
    principal: PrincipalDep,
    ctx: AdminContextDep,
) -> Response:
    """当前线上版本还引用它时 409；只有草稿引用的照删，草稿校验会报 TOOL_BINDING_NOT_FOUND。"""
    await bindings_service.delete_binding(ctx, agent, binding_id)
    return Response(status_code=HTTPStatus.NO_CONTENT)
