"""用量接口（docs/design/model-hub-v2.md 第 5 节）。

路由挂 model.read；按知识库、用户、凭据分组或筛选，以及查明细，要 model.manage，
在函数里用 Principal.has 判断，不够时 403 并记拒绝审计（第 5.3 节）。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from app.core.audit import AuditSink
from app.core.pagination import CursorPage
from app.iam.deps import AuditSinkDep, record_denial
from app.iam.errors import forbidden
from app.iam.principal import Principal
from app.model_hub.admin.usage import usage_query_from
from app.model_hub.api.deps import ReaderDep, ServiceDep, read_guard
from app.model_hub.domain.usage import UsageGroupBy
from app.model_hub.schemas.usage import (
    UsageGroupsOut,
    UsageGroupsQueryIn,
    UsageQueryIn,
    UsageRecordOut,
    UsageRecordsQueryIn,
    UsageSummaryOut,
    UsageTrendOut,
    UsageTrendQueryIn,
)

router = APIRouter(prefix="/usage")

MANAGE_PERMISSION = "model.manage"
# 凭据前缀本来只给管理者；按人、按库的花费会暴露别人的使用情况和库名
_MANAGE_GROUPS = frozenset({UsageGroupBy.KB, UsageGroupBy.USER, UsageGroupBy.CREDENTIAL})
_MANAGE_FILTERS = ("credential_id", "kb_id", "document_id", "user_id")
RECORDS_SCOPE = "records"


def _manage_scope(params: UsageQueryIn, group_by: UsageGroupBy | None = None) -> str | None:
    """这次查询里要 model.manage 的部分，写进拒绝审计；都不需要时为空。"""
    if group_by in _MANAGE_GROUPS:
        return f"group_by={group_by}"
    used = [name for name in _MANAGE_FILTERS if getattr(params, name) is not None]
    return f"filter={','.join(used)}" if used else None


async def _require_manage(
    request: Request, audit: AuditSink, principal: Principal, *, scope: str | None
) -> None:
    if scope is None or principal.has(MANAGE_PERMISSION):
        return
    await record_denial(
        request,
        audit,
        principal,
        error_code="PERMISSION_DENIED",
        summary={"permission": MANAGE_PERMISSION, "scope": scope},
    )
    raise forbidden()


@router.get("/summary", response_model=UsageSummaryOut, dependencies=[Depends(read_guard)])
async def usage_summary_endpoint(
    *,
    params: Annotated[UsageQueryIn, Query()],
    service: ServiceDep,
    reader: ReaderDep,
    request: Request,
    audit: AuditSinkDep,
) -> UsageSummaryOut:
    """时间范围内的调用次数、失败数、Token、费用与延迟分位数。"""
    await _require_manage(request, audit, reader, scope=_manage_scope(params))
    return await service.usage.summary(usage_query_from(params))


@router.get("/groups", response_model=UsageGroupsOut, dependencies=[Depends(read_guard)])
async def usage_groups_endpoint(
    *,
    params: Annotated[UsageGroupsQueryIn, Query()],
    service: ServiceDep,
    reader: ReaderDep,
    request: Request,
    audit: AuditSinkDep,
) -> UsageGroupsOut:
    """按模型、供应商、路由、类别、用途、知识库、用户或凭据分组的合计。"""
    await _require_manage(request, audit, reader, scope=_manage_scope(params, params.group_by))
    return await service.usage.groups(
        usage_query_from(params), group_by=params.group_by, limit=params.limit
    )


@router.get("/trend", response_model=UsageTrendOut, dependencies=[Depends(read_guard)])
async def usage_trend_endpoint(
    *,
    params: Annotated[UsageTrendQueryIn, Query()],
    service: ServiceDep,
    reader: ReaderDep,
    request: Request,
    audit: AuditSinkDep,
) -> UsageTrendOut:
    """按日或按小时分桶的趋势，空桶补 0。"""
    await _require_manage(request, audit, reader, scope=_manage_scope(params))
    return await service.usage.trend(
        usage_query_from(params), granularity=params.granularity, tz=params.tz
    )


@router.get(
    "/records", response_model=CursorPage[UsageRecordOut], dependencies=[Depends(read_guard)]
)
async def usage_records_endpoint(
    *,
    params: Annotated[UsageRecordsQueryIn, Query()],
    service: ServiceDep,
    reader: ReaderDep,
    request: Request,
    audit: AuditSinkDep,
) -> CursorPage[UsageRecordOut]:
    """计量流水明细，按 id 倒序翻页；要 model.manage。"""
    await _require_manage(request, audit, reader, scope=RECORDS_SCOPE)
    return await service.usage.records(
        usage_query_from(params), cursor=params.cursor, limit=params.limit
    )
