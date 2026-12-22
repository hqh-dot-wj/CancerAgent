"""HTTP 请求节点的出网白名单（docs/design/toolhub-v1.md 第 5.3、9.2 节「白名单」）。

路径相对 /api/admin/v1。读要 tool.read，写要 tool.manage，实现在 admin/egress_service.py。
新建、修改的响应头带 ETag，和响应体的 etag 相同。
"""

from __future__ import annotations

from http import HTTPStatus

from fastapi import APIRouter, Depends, Response

from app.toolhub.admin import egress_service
from app.toolhub.admin.context import ETAG_HEADER, AdminContextDep
from app.toolhub.api.deps import (
    PRECONDITION_RESPONSES,
    IdempotencyKeyHeader,
    IfMatchHeader,
    ToolManager,
    ToolReader,
    manage_guard,
    problem,
)
from app.toolhub.schemas import EgressRuleCreateIn, EgressRuleOut, EgressRuleUpdateIn

RULES_PATH = "/egress-rules"
RULE_PATH = "/egress-rules/{rule_id}"

router = APIRouter()

_INVALID = problem(HTTPStatus.BAD_REQUEST, "EGRESS_RULE_INVALID")
_NOT_FOUND = problem(HTTPStatus.NOT_FOUND, "EGRESS_RULE_NOT_FOUND")


@router.get(RULES_PATH, response_model=list[EgressRuleOut])
async def list_rules_endpoint(
    *, principal: ToolReader, ctx: AdminContextDep
) -> list[EgressRuleOut]:
    """全部规则，不分页，最多 500 条；按主机、协议、端口、路径前缀排序。"""
    return await egress_service.list_all_rules(ctx)


@router.post(
    RULES_PATH,
    response_model=EgressRuleOut,
    status_code=HTTPStatus.CREATED,
    dependencies=[Depends(manage_guard)],
    responses=_INVALID | problem(HTTPStatus.CONFLICT, "EGRESS_RULE_DUPLICATE", "EGRESS_RULE_LIMIT"),
)
async def create_rule_endpoint(
    data: EgressRuleCreateIn,
    *,
    principal: ToolManager,
    ctx: AdminContextDep,
    response: Response,
    idempotency_key: IdempotencyKeyHeader = None,
) -> EgressRuleOut:
    """主机按 punycode 小写存；port 不填时按协议取 443 或 80。"""
    out = await egress_service.create_rule(ctx, data, idempotency_key)
    response.headers[ETAG_HEADER] = out.etag
    return out


@router.patch(
    RULE_PATH,
    response_model=EgressRuleOut,
    dependencies=[Depends(manage_guard)],
    responses=_INVALID
    | _NOT_FOUND
    | problem(HTTPStatus.CONFLICT, "EGRESS_RULE_DUPLICATE")
    | PRECONDITION_RESPONSES,
)
async def update_rule_endpoint(
    rule_id: str,
    data: EgressRuleUpdateIn,
    *,
    principal: ToolManager,
    ctx: AdminContextDep,
    response: Response,
    if_match: IfMatchHeader = None,
) -> EgressRuleOut:
    out = await egress_service.update_rule(ctx, rule_id, data, if_match=if_match)
    response.headers[ETAG_HEADER] = out.etag
    return out


@router.delete(
    RULE_PATH,
    status_code=HTTPStatus.NO_CONTENT,
    response_class=Response,
    dependencies=[Depends(manage_guard)],
    responses=_NOT_FOUND,
)
async def delete_rule_endpoint(
    rule_id: str, *, principal: ToolManager, ctx: AdminContextDep
) -> Response:
    """用到这个地址的 HTTP 请求节点运行时会失败；确认弹窗由前端给。"""
    await egress_service.delete_rule(ctx, rule_id)
    return Response(status_code=HTTPStatus.NO_CONTENT)
