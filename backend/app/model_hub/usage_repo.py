"""计量流水的聚合与明细查询（UsageQueryStore 的 SQLAlchemy 实现）。

docs/design/model-hub-v2.md 第 5.4 节。只读：聚合直接查 model_usage_log，
靠第 2.2 节的索引和时间范围上限控制开销。和 repo.py 同层、不互相 import。

psycopg 走服务端参数绑定，SELECT 和 GROUP BY 里同一个带参数的表达式会被当成两个不同的表达式，
所以分组键只用不带参数的表达式（空值折成字面量空串），趋势的分桶先在子查询里算好再分组。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import fields
from datetime import UTC, datetime, time, timedelta
from http import HTTPStatus
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import ColumnElement, Row, String, case, func, literal_column, null, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute
from sqlalchemy.sql.selectable import CTE

from app.core.errors import AppError
from app.core.pagination import CursorPayload, capped_count, decode_cursor, encode_cursor
from app.model_hub.domain.enums import BillingUnit
from app.model_hub.domain.usage import (
    UNLABELED_PURPOSE,
    UsageGranularity,
    UsageGroupBy,
    UsageGroupData,
    UsageGroupsData,
    UsageQuery,
    UsageRecordData,
    UsageRecordPage,
    UsageTotalsData,
    UsageTrendPointData,
)
from app.model_hub.routing.capabilities import ROUTE_PREFIX
from app.model_hub.tables import (
    ModelTable,
    ModelUsageLogTable,
    ProviderCredentialTable,
    ProviderTable,
)

__all__ = ["SqlAlchemyUsageQueryStore"]

Log = ModelUsageLogTable

STATUS_OK = "ok"
P50 = 0.5
P95 = 0.95
CREDENTIAL_LABEL_SEPARATOR = " · "
ONE_HOUR = timedelta(hours=1)
ONE_DAY = timedelta(days=1)
# 分组时把空值折成空串（不带参数，见文件头）；出结果时空串还原成「未标注」
_EMPTY_KEY: ColumnElement[str] = literal_column("''", String())

# 结果行的列数和类型随查询而变，这里统一按属性名取值
type ResultRow = Row[*tuple[Any, ...]]
# 名称来源：主键列和名称列，或拼出来的名称表达式
type LabelColumn = InstrumentedAttribute[str] | ColumnElement[str]

_EQUALITY_FILTERS: tuple[tuple[str, InstrumentedAttribute[Any]], ...] = (
    ("provider_id", Log.provider_id),
    ("model_id", Log.model_id),
    ("requested_target", Log.requested_target),
    ("category", Log.category),
    ("credential_id", Log.credential_id),
    ("kb_id", Log.kb_id),
    ("document_id", Log.document_id),
    ("user_id", Log.user_id),
    ("status", Log.status),
)

_GROUP_COLUMNS: dict[UsageGroupBy, InstrumentedAttribute[Any]] = {
    UsageGroupBy.MODEL: Log.model_id,
    UsageGroupBy.PROVIDER: Log.provider_id,
    UsageGroupBy.ROUTE: Log.requested_target,
    UsageGroupBy.CATEGORY: Log.category,
    UsageGroupBy.PURPOSE: Log.purpose,
    UsageGroupBy.KB: Log.kb_id,
    UsageGroupBy.USER: Log.user_id,
    UsageGroupBy.CREDENTIAL: Log.credential_id,
}

_LABEL_SOURCES: dict[UsageGroupBy, tuple[InstrumentedAttribute[str], LabelColumn]] = {
    UsageGroupBy.MODEL: (ModelTable.id, ModelTable.display_name),
    UsageGroupBy.PROVIDER: (ProviderTable.id, ProviderTable.name),
    UsageGroupBy.CREDENTIAL: (
        ProviderCredentialTable.id,
        func.concat_ws(
            CREDENTIAL_LABEL_SEPARATOR,
            ProviderCredentialTable.label,
            ProviderCredentialTable.secret_prefix,
        ),
    ),
}

_RECORD_FIELDS = tuple(item.name for item in fields(UsageRecordData))


def _conditions(query: UsageQuery) -> list[ColumnElement[bool]]:
    """时间范围是左闭右开；purpose 传「none」表示未标注。"""
    conditions: list[ColumnElement[bool]] = [
        Log.created_at >= query.since,
        Log.created_at < query.until,
    ]
    for name, column in _EQUALITY_FILTERS:
        value = getattr(query, name)
        if value is not None:
            conditions.append(column == value)
    if query.purpose == UNLABELED_PURPOSE:
        conditions.append(Log.purpose.is_(None))
    elif query.purpose is not None:
        conditions.append(Log.purpose == query.purpose)
    return conditions


def _group_conditions(group_by: UsageGroupBy) -> list[ColumnElement[bool]]:
    # 按路由分组只算以 @ 开头的请求目标：直接点名模型或向量空间的调用不算路由
    if group_by is UsageGroupBy.ROUTE:
        return [Log.requested_target.startswith(ROUTE_PREFIX)]
    return []


def _sum(column: InstrumentedAttribute[Any], name: str) -> ColumnElement[Any]:
    return func.coalesce(func.sum(column), 0).label(name)


def _totals_columns() -> tuple[ColumnElement[Any], ...]:
    succeeded = Log.status == STATUS_OK
    return (
        func.count().label("calls"),
        func.count().filter(Log.status != STATUS_OK).label("failed_calls"),
        _sum(Log.input_tokens, "input_tokens"),
        _sum(Log.output_tokens, "output_tokens"),
        _sum(Log.reasoning_tokens, "reasoning_tokens"),
        _sum(Log.cached_input_tokens, "cached_input_tokens"),
        _sum(Log.cost_cny, "cost_cny"),
        func.count().filter(Log.estimated_usage.is_(True)).label("estimated_calls"),
        func.percentile_cont(P50)
        .within_group(Log.latency_ms)
        .filter(succeeded)
        .label("p50_latency_ms"),
        func.percentile_cont(P95)
        .within_group(Log.latency_ms)
        .filter(succeeded)
        .label("p95_latency_ms"),
    )


def _optional_float(value: Any) -> float | None:
    return None if value is None else float(value)


def _totals(row: ResultRow, units: dict[str, float]) -> UsageTotalsData:
    return UsageTotalsData(
        calls=int(row.calls),
        failed_calls=int(row.failed_calls),
        input_tokens=int(row.input_tokens),
        output_tokens=int(row.output_tokens),
        reasoning_tokens=int(row.reasoning_tokens),
        cached_input_tokens=int(row.cached_input_tokens),
        cost_cny=float(row.cost_cny),
        unit_quantity=units,
        estimated_calls=int(row.estimated_calls),
        p50_latency_ms=_optional_float(row.p50_latency_ms),
        p95_latency_ms=_optional_float(row.p95_latency_ms),
    )


def _non_token_units() -> ColumnElement[bool]:
    return Log.billing_unit != BillingUnit.TOKENS.value


def _bucket_cte(
    key: ColumnElement[str], conditions: Sequence[ColumnElement[bool]], limit: int
) -> CTE:
    """给每个分组排名（费用降序、调用数降序、key 升序），排在 limit 之后的 bucket 为空 = 其他。"""
    ranking = func.row_number().over(
        order_by=(func.sum(Log.cost_cny).desc(), func.count().desc(), key.asc())
    )
    ranked = (
        select(key.label("k"), ranking.label("rn"))
        .where(*conditions)
        .group_by(key)
        .subquery("usage_ranked")
    )
    bucket = case((ranked.c.rn <= limit, ranked.c.k), else_=null())
    return select(ranked.c.k, ranked.c.rn, bucket.label("bucket")).cte("usage_buckets")


def _groups_from(
    rows: Sequence[ResultRow], units: dict[str | None, dict[str, float]]
) -> UsageGroupsData:
    items: list[UsageGroupData] = []
    others: UsageTotalsData | None = None
    for row in sorted(rows, key=lambda item: int(item.rank)):
        totals = _totals(row, units.get(row.bucket, {}))
        if row.bucket is None:
            others = totals
        else:
            items.append(UsageGroupData(key=row.bucket or None, totals=totals))
    return UsageGroupsData(items=tuple(items), others=others)


def _units_by_bucket(rows: Sequence[ResultRow]) -> dict[str | None, dict[str, float]]:
    units: dict[str | None, dict[str, float]] = {}
    for row in rows:
        units.setdefault(row.bucket, {})[str(row.billing_unit)] = float(row.quantity)
    return units


def _first_bucket(since: datetime, granularity: UsageGranularity, zone: ZoneInfo) -> datetime:
    local = since.astimezone(zone)
    if granularity is UsageGranularity.HOUR:
        return local.replace(minute=0, second=0, microsecond=0)
    return datetime.combine(local.date(), time(), tzinfo=zone)


def _next_bucket(current: datetime, granularity: UsageGranularity, zone: ZoneInfo) -> datetime:
    # 按小时走绝对时间；按日走当地日历，夏令时那天的桶是 23 或 25 小时
    if granularity is UsageGranularity.HOUR:
        return (current.astimezone(UTC) + ONE_HOUR).astimezone(zone)
    return datetime.combine(current.date() + ONE_DAY, time(), tzinfo=zone)


def _bucket_starts(
    query: UsageQuery, granularity: UsageGranularity, zone: ZoneInfo
) -> list[datetime]:
    """时间范围覆盖到的每个桶的起点（UTC），用来给没有流水的桶补 0。"""
    starts: list[datetime] = []
    current = _first_bucket(query.since, granularity, zone)
    while current < query.until:
        starts.append(current.astimezone(UTC))
        current = _next_bucket(current, granularity, zone)
    return starts


def _trend_point(row: ResultRow) -> UsageTrendPointData:
    return UsageTrendPointData(
        bucket_start=row.bucket_start.astimezone(UTC),
        calls=int(row.calls),
        failed_calls=int(row.failed_calls),
        input_tokens=int(row.input_tokens),
        output_tokens=int(row.output_tokens),
        cost_cny=float(row.cost_cny),
    )


def _cursor_id(cursor: str) -> uuid.UUID:
    payload = decode_cursor(cursor)
    try:
        return uuid.UUID(payload.id)
    except ValueError as exc:
        raise AppError(
            status_code=HTTPStatus.BAD_REQUEST,
            code="INVALID_CURSOR",
            title="分页游标无效",
            detail="无法解析请求传入的分页 cursor 参数",
        ) from exc


def _record(row: ResultRow) -> UsageRecordData:
    values = row._asdict()
    return UsageRecordData(**{**values, "id": str(values["id"])})


def _record_page(
    rows: Sequence[ResultRow], limit: int, counted: tuple[int, bool]
) -> UsageRecordPage:
    items = tuple(_record(row) for row in rows[:limit])
    has_more = len(rows) > limit
    next_cursor = None
    if has_more and items:
        last = items[-1]
        payload = CursorPayload(sort_value=last.created_at.isoformat(), id=last.id)
        next_cursor = encode_cursor(payload)
    total, capped = counted
    return UsageRecordPage(
        items=items, next_cursor=next_cursor, has_more=has_more, total=total, total_capped=capped
    )


class SqlAlchemyUsageQueryStore:
    """在请求会话上只读查询；不提交、不写库。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def summary(self, query: UsageQuery) -> UsageTotalsData:
        conditions = _conditions(query)
        row = (await self._session.execute(select(*_totals_columns()).where(*conditions))).one()
        units_stmt = (
            select(Log.billing_unit, func.sum(Log.unit_quantity).label("quantity"))
            .where(*conditions, _non_token_units())
            .group_by(Log.billing_unit)
        )
        unit_rows = (await self._session.execute(units_stmt)).all()
        units = {str(item.billing_unit): float(item.quantity) for item in unit_rows}
        return _totals(row, units)

    async def groups(
        self, query: UsageQuery, *, group_by: UsageGroupBy, limit: int
    ) -> UsageGroupsData:
        conditions = [*_conditions(query), *_group_conditions(group_by)]
        key = func.coalesce(_GROUP_COLUMNS[group_by], _EMPTY_KEY)
        buckets = _bucket_cte(key, conditions, limit)
        totals_stmt = (
            select(buckets.c.bucket, func.min(buckets.c.rn).label("rank"), *_totals_columns())
            .select_from(Log)
            .join(buckets, key == buckets.c.k)
            .where(*conditions)
            .group_by(buckets.c.bucket)
        )
        units_stmt = (
            select(
                buckets.c.bucket,
                Log.billing_unit,
                func.sum(Log.unit_quantity).label("quantity"),
            )
            .select_from(Log)
            .join(buckets, key == buckets.c.k)
            .where(*conditions, _non_token_units())
            .group_by(buckets.c.bucket, Log.billing_unit)
        )
        rows = (await self._session.execute(totals_stmt)).all()
        unit_rows = (await self._session.execute(units_stmt)).all()
        return _groups_from(rows, _units_by_bucket(unit_rows))

    async def trend(
        self, query: UsageQuery, *, granularity: UsageGranularity, tz: str
    ) -> tuple[UsageTrendPointData, ...]:
        bucket = func.date_trunc(granularity.value, Log.created_at, tz)
        rows_in_range = (
            select(
                bucket.label("bucket_start"),
                Log.status,
                Log.input_tokens,
                Log.output_tokens,
                Log.cost_cny,
            )
            .where(*_conditions(query))
            .subquery("usage_rows")
        )
        stmt = select(
            rows_in_range.c.bucket_start,
            func.count().label("calls"),
            func.count().filter(rows_in_range.c.status != STATUS_OK).label("failed_calls"),
            func.coalesce(func.sum(rows_in_range.c.input_tokens), 0).label("input_tokens"),
            func.coalesce(func.sum(rows_in_range.c.output_tokens), 0).label("output_tokens"),
            func.coalesce(func.sum(rows_in_range.c.cost_cny), 0).label("cost_cny"),
        ).group_by(rows_in_range.c.bucket_start)
        rows = (await self._session.execute(stmt)).all()
        found = {point.bucket_start: point for point in map(_trend_point, rows)}
        starts = _bucket_starts(query, granularity, ZoneInfo(tz))
        merged = {start: UsageTrendPointData(bucket_start=start) for start in starts} | found
        return tuple(merged[start] for start in sorted(merged))

    async def records(
        self, query: UsageQuery, *, cursor: str | None, limit: int
    ) -> UsageRecordPage:
        """按 id 倒序：id 是 UUIDv7，和写入时间同序，走主键索引。"""
        conditions = _conditions(query)
        counted = await capped_count(self._session, select(Log.id).where(*conditions))
        stmt = select(*(getattr(Log, name) for name in _RECORD_FIELDS)).where(*conditions)
        if cursor:
            stmt = stmt.where(Log.id < _cursor_id(cursor))
        result = await self._session.execute(stmt.order_by(Log.id.desc()).limit(limit + 1))
        return _record_page(result.all(), limit, counted)

    async def describe(self, group_by: UsageGroupBy, keys: Sequence[str]) -> dict[str, str]:
        source = _LABEL_SOURCES.get(group_by)
        ids = sorted({key for key in keys if key})
        if source is None or not ids:
            return {}
        id_column, label = source
        stmt = select(id_column.label("id"), label.label("label")).where(id_column.in_(ids))
        rows = (await self._session.execute(stmt)).all()
        return {str(row.id): str(row.label) for row in rows}
