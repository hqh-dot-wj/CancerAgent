"""审计日志接口：列表（键集翻页）与 CSV 导出。

查看与导出是两个权限码：能看不等于能整批带走。
查询存储与导出数据源都做成依赖，测试里用 dependency_overrides 换成内存实现。
"""

from __future__ import annotations

from datetime import UTC, datetime
from http import HTTPStatus
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse

from app.core.audit import ActorType, AuditActor, AuditEvent, AuditOutcome
from app.core.pagination import CursorPage, CursorPayload, decode_cursor, encode_cursor
from app.iam.audit_query import (
    CSV_MEDIA_TYPE,
    EXPORT_MAX_ROWS,
    AuditExportSource,
    AuditLogFilter,
    AuditQueryStore,
    SqlAuditExportSource,
    SqlAuditQueryStore,
    audit_cursor,
    iter_audit_csv,
    parse_audit_cursor,
)
from app.iam.deps import AuditSinkDep, DbSessionDep, require_permission
from app.iam.errors import bad_request, uninitialized
from app.iam.ports import PageRequest
from app.iam.principal import Principal
from app.iam.schemas.audit import AuditLogOut

DEFAULT_PAGE_LIMIT = 20
MAX_PAGE_LIMIT = 100
FILTER_MAX_LENGTH = 128
EXPORT_FILENAME_FORMAT = "audit-%Y%m%d-%H%M%S.csv"

router = APIRouter(prefix="/api/admin/v1/audit", tags=["admin-audit"])

read_guard = require_permission("audit.log.read")
export_guard = require_permission("audit.log.export")


# ---------------------------------------------------------------- 依赖


async def get_audit_query_store(session: DbSessionDep) -> AuditQueryStore:
    """列表查询走请求级会话。"""
    return SqlAuditQueryStore(session)


async def get_audit_export_source(request: Request) -> AuditExportSource:
    """导出自己开会话：响应体开始流式输出时，请求级会话已经提交并关闭。"""
    db = getattr(request.app.state, "db", None)
    if db is None:
        raise uninitialized("数据库会话工厂未就绪")
    return SqlAuditExportSource(db.session_factory)


def _blank_to_none(value: str | None) -> str | None:
    stripped = value.strip() if value is not None else ""
    return stripped or None


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)


async def audit_log_filters(
    *,
    actor: Annotated[
        str | None,
        Query(max_length=FILTER_MAX_LENGTH, description="操作人姓名（模糊）或操作人 ID（精确）"),
    ] = None,
    category: Annotated[str | None, Query(max_length=FILTER_MAX_LENGTH)] = None,
    action: Annotated[str | None, Query(max_length=FILTER_MAX_LENGTH)] = None,
    outcome: Annotated[AuditOutcome | None, Query()] = None,
    resource_type: Annotated[str | None, Query(max_length=FILTER_MAX_LENGTH)] = None,
    resource_id: Annotated[str | None, Query(max_length=FILTER_MAX_LENGTH)] = None,
    since: Annotated[
        datetime | None, Query(description="起始时间（含），ISO 8601，不带时区按 UTC")
    ] = None,
    until: Annotated[
        datetime | None, Query(description="截止时间（不含），ISO 8601，不带时区按 UTC")
    ] = None,
) -> AuditLogFilter:
    filters = AuditLogFilter(
        actor=_blank_to_none(actor),
        category=_blank_to_none(category),
        action=_blank_to_none(action),
        outcome=outcome,
        resource_type=_blank_to_none(resource_type),
        resource_id=_blank_to_none(resource_id),
        since=_as_utc(since),
        until=_as_utc(until),
    )
    if filters.since is not None and filters.until is not None and filters.since > filters.until:
        raise bad_request("INVALID_TIME_RANGE", "时间范围无效", "since 不能晚于 until")
    return filters


QueryStoreDep = Annotated[AuditQueryStore, Depends(get_audit_query_store)]
ExportSourceDep = Annotated[AuditExportSource, Depends(get_audit_export_source)]
FiltersDep = Annotated[AuditLogFilter, Depends(audit_log_filters)]
ExportPrincipalDep = Annotated[Principal, Depends(export_guard)]


def _decode_after(cursor: str | None) -> CursorPayload | None:
    if not cursor:
        return None
    payload = decode_cursor(cursor)
    try:
        parse_audit_cursor(payload)
    except ValueError as exc:
        raise bad_request(
            "INVALID_CURSOR", "分页游标无效", "无法解析请求传入的分页 cursor 参数"
        ) from exc
    return payload


def _actor_of(principal: Principal) -> AuditActor:
    return AuditActor(
        actor_id=principal.user_id,
        actor_type=ActorType.USER,
        actor_name=principal.display_name,
        ip=principal.client_ip,
        user_agent=principal.user_agent,
    )


# ---------------------------------------------------------------- 接口


@router.get(
    "/logs",
    response_model=CursorPage[AuditLogOut],
    dependencies=[Depends(read_guard)],
)
async def list_audit_logs_endpoint(
    *,
    store: QueryStoreDep,
    filters: FiltersDep,
    cursor: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_LIMIT)] = DEFAULT_PAGE_LIMIT,
) -> CursorPage[AuditLogOut]:
    """按时间倒序翻页查看审计日志。"""
    page = await store.list_audit_logs(
        filters, PageRequest(limit=limit, after=_decode_after(cursor))
    )
    last = page.items[-1] if page.has_more and page.items else None
    return CursorPage[AuditLogOut](
        items=[AuditLogOut.model_validate(record) for record in page.items],
        next_cursor=encode_cursor(audit_cursor(last)) if last is not None else None,
        has_more=page.has_more,
        total=page.total,
        total_capped=page.total_capped,
    )


@router.get(
    "/logs/export",
    response_class=StreamingResponse,
    responses={
        HTTPStatus.OK: {
            "description": "UTF-8 带 BOM 的 CSV",
            "content": {"text/csv": {"schema": {"type": "string"}}},
        }
    },
)
async def export_audit_logs(
    *,
    principal: ExportPrincipalDep,
    audit: AuditSinkDep,
    source: ExportSourceDep,
    filters: FiltersDep,
) -> StreamingResponse:
    """导出审计日志为 CSV，最多 EXPORT_MAX_ROWS 行；导出本身在请求事务里记一条审计。"""
    await audit.record(
        AuditEvent(
            action="audit.log.export",
            category="audit",
            summary={"filters": filters.to_summary()},
            actor=_actor_of(principal),
        )
    )
    batches = source.stream_audit_logs(filters, max_rows=EXPORT_MAX_ROWS)
    filename = datetime.now(tz=UTC).strftime(EXPORT_FILENAME_FORMAT)
    return StreamingResponse(
        iter_audit_csv(batches),
        media_type=CSV_MEDIA_TYPE,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )
