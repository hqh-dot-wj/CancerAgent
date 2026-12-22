"""HTTP 请求节点的凭据与目标检查（docs/design/toolhub-v1.md 第 2.4、6、8.5、9.2 节）。

路径相对 /api/admin/v1。读要智能体的 view，写和目标检查要 edit，实现在
admin/http_credentials_service.py。凭据不属于路径里的智能体时一律 404 HTTP_CREDENTIAL_NOT_FOUND；
密钥只写不读。新建、修改的响应头带 ETag，和响应体的 etag 相同。
"""

from __future__ import annotations

from http import HTTPStatus

from fastapi import APIRouter, Response

from app.iam.deps import PrincipalDep
from app.toolhub.admin import http_credentials_service as service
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
from app.toolhub.schemas import (
    HttpCredentialCreateIn,
    HttpCredentialOut,
    HttpCredentialUpdateIn,
    HttpTargetCheckIn,
    HttpTargetCheckOut,
)

CREDENTIALS_PATH = "/agents/{agent_id}/http-credentials"
CREDENTIAL_PATH = "/agents/{agent_id}/http-credentials/{credential_id}"
TARGET_CHECK_PATH = "/agents/{agent_id}/http-targets/check"

router = APIRouter()

_NOT_FOUND = problem(HTTPStatus.NOT_FOUND, "HTTP_CREDENTIAL_NOT_FOUND")
_DUPLICATE = problem(HTTPStatus.CONFLICT, "HTTP_CREDENTIAL_NAME_DUPLICATE")


@router.get(CREDENTIALS_PATH, response_model=list[HttpCredentialOut])
async def list_credentials_endpoint(
    agent_id: str, *, agent: ViewableAgent, ctx: AdminContextDep
) -> list[HttpCredentialOut]:
    """这个智能体的全部 HTTP 凭据，按名称排序。"""
    return await service.list_agent_credentials(ctx, agent)


@router.post(
    CREDENTIALS_PATH,
    response_model=HttpCredentialOut,
    status_code=HTTPStatus.CREATED,
    responses=problem(HTTPStatus.BAD_REQUEST, "HEADER_NOT_ALLOWED") | _DUPLICATE,
)
async def create_credential_endpoint(
    agent_id: str,
    data: HttpCredentialCreateIn,
    *,
    agent: EditableAgent,
    principal: PrincipalDep,
    ctx: AdminContextDep,
    response: Response,
    idempotency_key: IdempotencyKeyHeader = None,
) -> HttpCredentialOut:
    """secret 按 kind 分：{token}、{username, password} 或 {value}；header 要带 header_name。"""
    out = await service.create_credential(ctx, agent, data, idempotency_key)
    response.headers[ETAG_HEADER] = out.etag
    return out


@router.patch(
    CREDENTIAL_PATH,
    response_model=HttpCredentialOut,
    responses=problem(HTTPStatus.BAD_REQUEST, "CREDENTIAL_KIND_MISMATCH")
    | _NOT_FOUND
    | _DUPLICATE
    | PRECONDITION_RESPONSES,
)
async def update_credential_endpoint(
    agent_id: str,
    credential_id: str,
    data: HttpCredentialUpdateIn,
    *,
    agent: EditableAgent,
    principal: PrincipalDep,
    ctx: AdminContextDep,
    response: Response,
    if_match: IfMatchHeader = None,
) -> HttpCredentialOut:
    """改名称、更换密钥、改目标源；kind 和 header_name 不能改。"""
    out = await service.update_credential(ctx, agent, credential_id, data, if_match=if_match)
    response.headers[ETAG_HEADER] = out.etag
    return out


@router.delete(
    CREDENTIAL_PATH,
    status_code=HTTPStatus.NO_CONTENT,
    response_class=Response,
    responses=_NOT_FOUND | in_use("CREDENTIAL_IN_USE"),
)
async def delete_credential_endpoint(
    agent_id: str,
    credential_id: str,
    *,
    agent: EditableAgent,
    principal: PrincipalDep,
    ctx: AdminContextDep,
) -> Response:
    """当前线上版本还引用它时 409 CREDENTIAL_IN_USE（带 references）。"""
    await service.delete_credential(ctx, agent, credential_id)
    return Response(status_code=HTTPStatus.NO_CONTENT)


@router.post(TARGET_CHECK_PATH, response_model=HttpTargetCheckOut)
async def check_http_target_endpoint(
    agent_id: str, data: HttpTargetCheckIn, *, agent: EditableAgent, ctx: AdminContextDep
) -> HttpTargetCheckOut:
    """画布即时提示：按 8.5 查地址；给了凭据再查它属于这个智能体、源和地址一致。不解析域名。"""
    return await service.check_http_target(ctx, agent, data)
