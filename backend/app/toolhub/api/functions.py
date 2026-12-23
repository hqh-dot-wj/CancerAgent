"""函数工具的接口（docs/design/executor-v1.md 10.2–10.7）。路径相对 /api/admin/v1。

路由里不写业务，都在 admin/functions_service.py。工具的通用接口（详情、改设置、启停、删除、
引用、授权）沿用 tools.py，函数工具上调 MCP 专有的接口（换连接、同步）报 409 TOOL_TYPE_MISMATCH。

- 看代码要 tool.manage：草稿、某个版本带代码；版本列表不带代码，tool.read 就能看；
- 草稿的 ETag 和工具的 ETag 是两个：改草稿、发布带草稿的（GET 草稿时拿到），改配置带工具的；
- 试运行、analyze、发布要连 executor，连不上时 503 EXECUTOR_UNAVAILABLE。
"""

from __future__ import annotations

from http import HTTPStatus

from fastapi import APIRouter, Depends, Response

from app.core.pagination import CursorPage
from app.toolhub.admin import functions_service
from app.toolhub.admin.context import ETAG_HEADER, AdminContextDep
from app.toolhub.api.deps import (
    DEFAULT_PAGE_LIMIT,
    PRECONDITION_RESPONSES,
    IdempotencyKeyHeader,
    IfMatchHeader,
    PageCursor,
    PageLimit,
    ToolManager,
    ToolReader,
    manage_guard,
    problem,
)
from app.toolhub.schemas import ToolOut
from app.toolhub.schemas.functions import (
    FunctionAnalyzeIn,
    FunctionAnalyzeOut,
    FunctionConfigIn,
    FunctionCreateIn,
    FunctionDraftIn,
    FunctionDraftOut,
    FunctionPublishIn,
    FunctionSchemaProblem,
    FunctionTestIn,
    FunctionTestOut,
    FunctionVersionItem,
    FunctionVersionOut,
)

FUNCTIONS_PATH = "/tools/functions"
FUNCTION_PATH = "/tools/{tool_id}/function"
VERSIONS_PATH = f"{FUNCTION_PATH}/versions"
VERSION_PATH = f"{VERSIONS_PATH}/{{version_id}}"

router = APIRouter()

_NOT_FOUND = problem(HTTPStatus.NOT_FOUND, "TOOL_NOT_FOUND")
_NOT_FUNCTION = problem(HTTPStatus.CONFLICT, "TOOL_TYPE_MISMATCH")
_EXECUTOR = problem(HTTPStatus.SERVICE_UNAVAILABLE, "EXECUTOR_UNAVAILABLE")
_SCHEMA_INVALID = problem(
    HTTPStatus.BAD_REQUEST, "FUNCTION_SCHEMA_INVALID", model=FunctionSchemaProblem
)


def _with_etag[T: ToolOut | FunctionDraftOut](response: Response, out: T) -> T:
    response.headers[ETAG_HEADER] = out.etag
    return out


@router.post(
    FUNCTIONS_PATH,
    response_model=ToolOut,
    status_code=HTTPStatus.CREATED,
    dependencies=[Depends(manage_guard)],
    responses=problem(HTTPStatus.CONFLICT, "TOOL_NAME_DUPLICATE"),
)
async def create_function_tool_endpoint(
    data: FunctionCreateIn,
    response: Response,
    *,
    principal: ToolManager,
    ctx: AdminContextDep,
    idempotency_key: IdempotencyKeyHeader = None,
) -> ToolOut:
    """建出工具和草稿，草稿里是默认代码（10.2）；同一事务里写全员「使用」的默认授权和审计。
    还没发布，没有操作，不能调用。"""
    out = await functions_service.create_function_tool(ctx, data, idempotency_key=idempotency_key)
    return _with_etag(response, out)


@router.get(FUNCTION_PATH, response_model=FunctionDraftOut, responses=_NOT_FOUND | _NOT_FUNCTION)
async def get_function_draft_endpoint(
    tool_id: str, response: Response, *, principal: ToolManager, ctx: AdminContextDep
) -> FunctionDraftOut:
    """草稿，含代码。"""
    return _with_etag(response, await functions_service.get_draft(ctx, tool_id))


@router.put(
    FUNCTION_PATH,
    response_model=FunctionDraftOut,
    dependencies=[Depends(manage_guard)],
    responses=_SCHEMA_INVALID
    | problem(HTTPStatus.BAD_REQUEST, "FUNCTION_OPERATION_IMMUTABLE", model=FunctionSchemaProblem)
    | _NOT_FOUND
    | _NOT_FUNCTION
    | PRECONDITION_RESPONSES,
)
async def update_function_draft_endpoint(
    tool_id: str,
    data: FunctionDraftIn,
    response: Response,
    *,
    principal: ToolManager,
    ctx: AdminContextDep,
    if_match: IfMatchHeader = None,
) -> FunctionDraftOut:
    """整份替换草稿，不影响线上。三份 schema 按 10.3、10.4 的规则校验，不合规 400
    FUNCTION_SCHEMA_INVALID，issues 带 JSON Pointer；第一次发布后改操作名 400
    FUNCTION_OPERATION_IMMUTABLE。If-Match 是草稿的 etag。"""
    out = await functions_service.update_draft(ctx, tool_id, data, if_match=if_match)
    return _with_etag(response, out)


@router.post(
    f"{FUNCTION_PATH}/analyze",
    response_model=FunctionAnalyzeOut,
    dependencies=[Depends(manage_guard)],
    responses=problem(
        HTTPStatus.BAD_REQUEST,
        "FUNCTION_ANALYZE_FAILED",
        "FUNCTION_SIGNATURE_MISMATCH",
        model=FunctionSchemaProblem,
    )
    | _NOT_FOUND
    | _NOT_FUNCTION
    | _EXECUTOR,
)
async def analyze_function_endpoint(
    tool_id: str, data: FunctionAnalyzeIn, *, principal: ToolManager, ctx: AdminContextDep
) -> FunctionAnalyzeOut:
    """在断网的沙箱里导入代码、读 main 的签名，按类型注解生成 schema 草稿（10.3）。
    导入就出错（语法错误等）400 FUNCTION_ANALYZE_FAILED；入口不对 400 FUNCTION_SIGNATURE_MISMATCH。
    不保存，生成的结果只填进编辑器。"""
    return await functions_service.analyze_source(ctx, tool_id, data)


@router.post(
    f"{FUNCTION_PATH}/test",
    response_model=FunctionTestOut,
    dependencies=[Depends(manage_guard)],
    responses=problem(
        HTTPStatus.BAD_REQUEST,
        "FUNCTION_ARGUMENTS_INVALID",
        "FUNCTION_CONFIG_INVALID",
        "SECRET_TOO_SHORT",
        model=FunctionSchemaProblem,
    )
    | _NOT_FOUND
    | problem(HTTPStatus.CONFLICT, "TOOL_TYPE_MISMATCH", "FUNCTION_NOT_PUBLISHED")
    | _EXECUTOR,
)
async def test_function_endpoint(
    tool_id: str, data: FunctionTestIn, *, principal: ToolManager, ctx: AdminContextDep
) -> FunctionTestOut:
    """在真实的沙箱里跑一次草稿或当前版本（10.6），资源限制、出网规则和正式调用一样。
    参数按 input_schema、配置按 config_schema 校验；config、secrets 只覆盖这一次，不保存。
    用户代码出错、超时照常 200，结果里带错误码。成功失败都记审计，摘要里不放参数和输出。"""
    return await functions_service.test_function(ctx, tool_id, data)


@router.post(
    f"{FUNCTION_PATH}/publish",
    response_model=FunctionVersionOut,
    dependencies=[Depends(manage_guard)],
    responses=problem(
        HTTPStatus.BAD_REQUEST,
        "FUNCTION_SCHEMA_INVALID",
        "FUNCTION_SIGNATURE_MISMATCH",
        "FUNCTION_ANALYZE_FAILED",
        model=FunctionSchemaProblem,
    )
    | _NOT_FOUND
    | problem(HTTPStatus.CONFLICT, "TOOL_TYPE_MISMATCH", "TOOL_REVOKED")
    | PRECONDITION_RESPONSES
    | _EXECUTOR,
)
async def publish_function_endpoint(
    tool_id: str,
    data: FunctionPublishIn,
    *,
    principal: ToolManager,
    ctx: AdminContextDep,
    if_match: IfMatchHeader = None,
) -> FunctionVersionOut:
    """校验草稿、在沙箱里 analyze 核对签名，再建版本、指为当前版本、写操作的定义和 outbox
    （10.2）。所有绑定马上改用新版本。If-Match 是草稿的 etag：发布的就是看到的那份。
    草稿和当前版本完全相同时不建新版本，原样返回当前版本，重试不会多出版本。"""
    return await functions_service.publish_function(ctx, tool_id, data, if_match=if_match)


@router.get(
    VERSIONS_PATH,
    response_model=CursorPage[FunctionVersionItem],
    responses=_NOT_FOUND | _NOT_FUNCTION,
)
async def list_function_versions_endpoint(
    tool_id: str,
    *,
    principal: ToolReader,
    ctx: AdminContextDep,
    cursor: PageCursor = None,
    limit: PageLimit = DEFAULT_PAGE_LIMIT,
) -> CursorPage[FunctionVersionItem]:
    """新的在前，不含代码。"""
    return await functions_service.list_versions(ctx, tool_id, cursor=cursor, limit=limit)


@router.get(
    VERSION_PATH,
    response_model=FunctionVersionOut,
    dependencies=[Depends(manage_guard)],
    responses=problem(HTTPStatus.NOT_FOUND, "TOOL_NOT_FOUND", "FUNCTION_VERSION_NOT_FOUND")
    | _NOT_FUNCTION,
)
async def get_function_version_endpoint(
    tool_id: str, version_id: str, *, principal: ToolManager, ctx: AdminContextDep
) -> FunctionVersionOut:
    """某个版本，含代码。"""
    return await functions_service.get_version(ctx, tool_id, version_id)


@router.post(
    f"{VERSION_PATH}/activate",
    response_model=ToolOut,
    dependencies=[Depends(manage_guard)],
    responses=problem(HTTPStatus.NOT_FOUND, "TOOL_NOT_FOUND", "FUNCTION_VERSION_NOT_FOUND")
    | problem(HTTPStatus.CONFLICT, "TOOL_TYPE_MISMATCH", "TOOL_REVOKED"),
)
async def activate_function_version_endpoint(
    tool_id: str,
    version_id: str,
    response: Response,
    *,
    principal: ToolManager,
    ctx: AdminContextDep,
) -> ToolOut:
    """回滚：当前版本指回这个版本，操作的定义跟着换，写 outbox（10.2）。所有绑定马上改用它。
    已经是当前版本的原样返回。"""
    out = await functions_service.activate_version(ctx, tool_id, version_id)
    return _with_etag(response, out)


@router.put(
    f"{FUNCTION_PATH}/config",
    response_model=ToolOut,
    dependencies=[Depends(manage_guard)],
    responses=problem(
        HTTPStatus.BAD_REQUEST,
        "FUNCTION_CONFIG_INVALID",
        "SECRET_TOO_SHORT",
        "CREDENTIAL_MODE_MISMATCH",
        model=FunctionSchemaProblem,
    )
    | _NOT_FOUND
    | _NOT_FUNCTION
    | PRECONDITION_RESPONSES,
)
async def update_function_config_endpoint(
    tool_id: str,
    data: FunctionConfigIn,
    response: Response,
    *,
    principal: ToolManager,
    ctx: AdminContextDep,
    if_match: IfMatchHeader = None,
) -> ToolOut:
    """工具级的配置和密钥（10.4），只给 shared 的工具；per_binding 的 400
    CREDENTIAL_MODE_MISMATCH，值填在绑定上。按当前版本的 config_schema 校验，还没发布时按草稿的。
    If-Match 是工具的 etag。"""
    out = await functions_service.update_config(ctx, tool_id, data, if_match=if_match)
    return _with_etag(response, out)
