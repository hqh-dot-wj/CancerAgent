"""工具的接口（docs/design/toolhub-v1.md 第 3、9.2 节「工具」）。路径相对 /api/admin/v1。

路由里不写业务：读和注册在 admin/tools_service.py，修改、换连接、启停、删除、手动同步在
admin/tools_changes.py。返回 ToolOut 的接口另带响应头 ETag（和响应体的 etag 相同），修改时放进
If-Match。
"""

from __future__ import annotations

from http import HTTPStatus
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response

from app.core.pagination import CursorPage
from app.toolhub.admin import tools_changes, tools_service
from app.toolhub.admin.context import ETAG_HEADER, AdminContextDep
from app.toolhub.api.deps import (
    DEFAULT_PAGE_LIMIT,
    PRECONDITION_RESPONSES,
    IdempotencyKeyHeader,
    IfMatchHeader,
    NameQuery,
    PageCursor,
    PageLimit,
    ToolListAccessDep,
    ToolManager,
    ToolReader,
    in_use,
    manage_guard,
    problem,
)
from app.toolhub.enums import ToolStatus, ToolType
from app.toolhub.repo.tools import ToolFilters
from app.toolhub.schemas import (
    ConnectionTestIn,
    ConnectionTestOut,
    ToolConnectionIn,
    ToolCreateIn,
    ToolDisabledOut,
    ToolListItem,
    ToolOut,
    ToolReferenceOut,
    ToolSyncOut,
    ToolUpdateIn,
    ToolUsableItem,
)

TOOLS_PATH = "/tools"
# 要排在 /tools/{tool_id}/… 之前定义
TEST_CONNECTION_PATH = "/tools/test-connection"
TOOL_PATH = "/tools/{tool_id}"

router = APIRouter()

_NOT_FOUND = problem(HTTPStatus.NOT_FOUND, "TOOL_NOT_FOUND")
_CONNECT_FAILED = problem(HTTPStatus.BAD_GATEWAY, "MCP_CONNECT_FAILED")
# 换连接、同步是 MCP 专有的：用在函数工具、从仓库装的工具上 409（executor-v1.md 10.4）
_MCP_ONLY = problem(HTTPStatus.CONFLICT, "TOOL_TYPE_MISMATCH")


def _with_etag[T: ToolOut](response: Response, out: T) -> T:
    response.headers[ETAG_HEADER] = out.etag
    return out


@router.get(TOOLS_PATH, response_model=CursorPage[ToolListItem] | CursorPage[ToolUsableItem])
async def list_tools_endpoint(
    *,
    access: ToolListAccessDep,
    ctx: AdminContextDep,
    q: NameQuery = None,
    status: Annotated[ToolStatus | None, Query()] = None,
    tool_type: Annotated[ToolType | None, Query(alias="type")] = None,
    cursor: PageCursor = None,
    limit: PageLimit = DEFAULT_PAGE_LIMIT,
) -> CursorPage[ToolListItem] | CursorPage[ToolUsableItem]:
    """q 按名称包含匹配。action=use 只列自己能用的，每项是 ToolUsableItem；不带时 ToolListItem。"""
    filters = ToolFilters(q=q, status=status, tool_type=tool_type)
    return await tools_service.list_tool_page(
        ctx, filters, usable_only=access.action == "use", cursor=cursor, limit=limit
    )


@router.post(
    TEST_CONNECTION_PATH,
    response_model=ConnectionTestOut,
    dependencies=[Depends(manage_guard)],
    responses=problem(HTTPStatus.BAD_REQUEST, "TOOL_URL_NOT_ALLOWED", "HEADER_NOT_ALLOWED")
    | _CONNECT_FAILED,
)
async def test_connection_endpoint(
    data: ConnectionTestIn, *, principal: ToolManager, ctx: AdminContextDep
) -> ConnectionTestOut:
    """不落库，整体超时 15 秒；返回协议版本、服务信息和操作预览（3.3）。"""
    return await tools_service.test_connection(ctx, data)


@router.post(
    TOOLS_PATH,
    response_model=ToolOut,
    status_code=HTTPStatus.CREATED,
    dependencies=[Depends(manage_guard)],
    responses=problem(
        HTTPStatus.BAD_REQUEST,
        "TOOL_URL_NOT_ALLOWED",
        "HEADER_NOT_ALLOWED",
        "CREDENTIAL_MODE_MISMATCH",
    )
    | problem(HTTPStatus.CONFLICT, "TOOL_NAME_DUPLICATE")
    | _CONNECT_FAILED,
)
async def create_tool_endpoint(
    data: ToolCreateIn,
    response: Response,
    *,
    principal: ToolManager,
    ctx: AdminContextDep,
    idempotency_key: IdempotencyKeyHeader = None,
) -> ToolOut:
    """重新取一次操作列表：哈希和请求里一致的按管理员的选择直接复核通过，其余记为待复核。
    同一事务里写工具、操作、全员「使用」的默认授权和审计（3.3）。"""
    out = await tools_service.create_tool(ctx, data, idempotency_key=idempotency_key)
    return _with_etag(response, out)


@router.get(TOOL_PATH, response_model=ToolOut, responses=_NOT_FOUND)
async def get_tool_endpoint(
    tool_id: str, response: Response, *, principal: ToolReader, ctx: AdminContextDep
) -> ToolOut:
    return _with_etag(response, await tools_service.get_tool_out(ctx, tool_id))


@router.patch(
    TOOL_PATH,
    response_model=ToolOut,
    dependencies=[Depends(manage_guard)],
    responses=problem(
        HTTPStatus.BAD_REQUEST, "CREDENTIAL_MODE_MISMATCH", "PACKAGE_TIMEOUT_EXCEEDED"
    )
    | _NOT_FOUND
    | problem(HTTPStatus.CONFLICT, "TOOL_NAME_DUPLICATE")
    | PRECONDITION_RESPONSES,
)
async def update_tool_endpoint(
    tool_id: str,
    data: ToolUpdateIn,
    response: Response,
    *,
    principal: ToolManager,
    ctx: AdminContextDep,
    if_match: IfMatchHeader = None,
) -> ToolOut:
    """改成 shared 清掉各绑定自带的凭据；改成 per_binding 时已有的绑定补上凭据前不能调用。
    从仓库装的工具，timeout_ms 不能超过包的清单写的上限。"""
    out = await tools_changes.update_tool(ctx, tool_id, data, if_match=if_match)
    return _with_etag(response, out)


@router.put(
    f"{TOOL_PATH}/connection",
    response_model=ToolOut,
    dependencies=[Depends(manage_guard)],
    responses=problem(
        HTTPStatus.BAD_REQUEST,
        "TOOL_URL_NOT_ALLOWED",
        "HEADER_NOT_ALLOWED",
        "CREDENTIAL_MODE_MISMATCH",
    )
    | _NOT_FOUND
    | _MCP_ONLY
    | PRECONDITION_RESPONSES
    | _CONNECT_FAILED,
)
async def update_connection_endpoint(
    tool_id: str,
    data: ToolConnectionIn,
    response: Response,
    *,
    principal: ToolManager,
    ctx: AdminContextDep,
    if_match: IfMatchHeader = None,
) -> ToolOut:
    """换地址或凭据：保存前先连一次，成功后立刻同步。"""
    out = await tools_changes.update_connection(ctx, tool_id, data, if_match=if_match)
    return _with_etag(response, out)


@router.post(
    f"{TOOL_PATH}/enable",
    response_model=ToolOut,
    dependencies=[Depends(manage_guard)],
    responses=_NOT_FOUND | problem(HTTPStatus.CONFLICT, "TOOL_REVOKED"),
)
async def enable_tool_endpoint(
    tool_id: str, response: Response, *, principal: ToolManager, ctx: AdminContextDep
) -> ToolOut:
    """已启用的原样返回；已吊销的不能启用。"""
    return _with_etag(response, await tools_changes.enable_tool(ctx, tool_id))


@router.post(
    f"{TOOL_PATH}/disable",
    response_model=ToolDisabledOut,
    dependencies=[Depends(manage_guard)],
    responses=_NOT_FOUND,
)
async def disable_tool_endpoint(
    tool_id: str, response: Response, *, principal: ToolManager, ctx: AdminContextDep
) -> ToolDisabledOut:
    """不检查引用；响应带受影响的智能体数，线上用到它的运行会报 TOOL_UNAVAILABLE（第 11 节）。"""
    return _with_etag(response, await tools_changes.disable_tool(ctx, tool_id))


@router.delete(
    TOOL_PATH,
    status_code=HTTPStatus.NO_CONTENT,
    response_class=Response,
    dependencies=[Depends(manage_guard)],
    responses=_NOT_FOUND | in_use("TOOL_IN_USE"),
)
async def delete_tool_endpoint(
    tool_id: str, *, principal: ToolManager, ctx: AdminContextDep
) -> Response:
    """线上版本都没引用它的任何绑定时连同绑定、授权行一起删；否则 409 TOOL_IN_USE。从仓库装的
    同时删掉保留的版本和存着的包。"""
    await tools_changes.delete_tool_by_id(ctx, tool_id)
    return Response(status_code=HTTPStatus.NO_CONTENT)


@router.post(
    f"{TOOL_PATH}/sync",
    response_model=ToolSyncOut,
    dependencies=[Depends(manage_guard)],
    responses=_NOT_FOUND | _MCP_ONLY | _CONNECT_FAILED,
)
async def sync_tool_endpoint(
    tool_id: str, *, principal: ToolManager, ctx: AdminContextDep
) -> ToolSyncOut:
    """手动同步，返回新增、变更、移除的操作名（3.4）。"""
    return await tools_changes.sync_tool(ctx, tool_id)


@router.get(f"{TOOL_PATH}/references", response_model=list[ToolReferenceOut], responses=_NOT_FOUND)
async def list_tool_references_endpoint(
    tool_id: str, *, principal: ToolReader, ctx: AdminContextDep
) -> list[ToolReferenceOut]:
    """工具的每个绑定一行：智能体、别名、当前线上版本是否在用。"""
    return await tools_service.list_tool_references(ctx, tool_id)
