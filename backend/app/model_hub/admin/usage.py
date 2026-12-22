"""用量查询的门面（docs/design/model-hub-v2.md 第 5 节），经 ModelHubService.usage 暴露。

这里不判权限：管理后台的路由（api/usage.py）判 model.read / model.manage，知识库的本库花费
接口判知识库的 view。时间范围、粒度和时区的校验在这里，各自返回 400 错误码。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from http import HTTPStatus
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.pagination import CursorPage
from app.model_hub.admin.references import ModelReferenceRegistry
from app.model_hub.domain.ports import ModelCatalogStore, UsageQueryStore
from app.model_hub.domain.usage import (
    UsageGranularity,
    UsageGroupBy,
    UsageQuery,
    UsageRecordData,
    UsageTotalsData,
)
from app.model_hub.schemas.usage import (
    USAGE_DEFAULT_RANGE_DAYS,
    USAGE_HOURLY_MAX_DAYS,
    USAGE_MAX_RANGE_DAYS,
    UsageGroupRowOut,
    UsageGroupsOut,
    UsageQueryIn,
    UsageRecordOut,
    UsageSummaryOut,
    UsageTotalsOut,
    UsageTrendOut,
    UsageTrendPointOut,
)

__all__ = ["ModelHubUsage", "UsageDeps", "check_usage_range", "usage_query_from"]

# 知识库登记的引用源按这个 kind 给出库名（第 6.8 节）
KB_LABEL_KIND = "kb"


def _bad_request(code: str, title: str, detail: str) -> AppError:
    return AppError(status_code=HTTPStatus.BAD_REQUEST, code=code, title=title, detail=detail)


def _range_too_large(max_days: int) -> AppError:
    return _bad_request(
        "MODEL_USAGE_RANGE_TOO_LARGE", "时间范围过大", f"时间范围不能超过 {max_days} 天"
    )


def check_usage_range(since: datetime, until: datetime) -> None:
    """since 要早于 until，跨度不超过 92 天。"""
    if since >= until:
        raise _bad_request("MODEL_USAGE_RANGE_INVALID", "时间范围无效", "since 要早于 until")
    if until - since > timedelta(days=USAGE_MAX_RANGE_DAYS):
        raise _range_too_large(USAGE_MAX_RANGE_DAYS)


def _plain(value: StrEnum | str | None) -> str | None:
    # 枚举转成普通字符串再进查询，驱动按值绑定
    return None if value is None else str(value)


def usage_query_from(params: UsageQueryIn) -> UsageQuery:
    """补默认时间范围并校验：since < until，不超过 92 天（400 MODEL_USAGE_RANGE_*）。"""
    until = params.until or datetime.now(UTC)
    since = params.since or until - timedelta(days=USAGE_DEFAULT_RANGE_DAYS)
    check_usage_range(since, until)
    return UsageQuery(
        since=since,
        until=until,
        provider_id=params.provider_id,
        model_id=params.model_id,
        requested_target=params.requested_target,
        category=_plain(params.category),
        purpose=_plain(params.purpose),
        credential_id=params.credential_id,
        kb_id=params.kb_id,
        document_id=params.document_id,
        user_id=params.user_id,
        status=params.status,
    )


def _check_trend(query: UsageQuery, granularity: UsageGranularity, tz: str) -> None:
    try:
        ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise _bad_request("MODEL_USAGE_TZ_INVALID", "时区无效", f"不认识的时区：{tz}") from exc
    hourly_limit = timedelta(days=USAGE_HOURLY_MAX_DAYS)
    if granularity is UsageGranularity.HOUR and query.until - query.since > hourly_limit:
        raise _range_too_large(USAGE_HOURLY_MAX_DAYS)


def _totals_fields(totals: UsageTotalsData) -> dict[str, Any]:
    return asdict(totals)


def _name_of(names: dict[str, str], key: str | None) -> str | None:
    return names.get(key) if key else None


@dataclass(frozen=True, slots=True)
class _RecordNames:
    """一页明细用到的名称，每类批量取一次。"""

    models: dict[str, str]
    providers: dict[str, str]
    kbs: dict[str, str]


def _record_out(record: UsageRecordData, names: _RecordNames) -> UsageRecordOut:
    return UsageRecordOut(
        **asdict(record),
        provider_name=_name_of(names.providers, record.provider_id),
        model_label=_name_of(names.models, record.model_id),
        kb_name=_name_of(names.kbs, record.kb_id),
    )


def _distinct(values: Sequence[str | None]) -> list[str]:
    return sorted({value for value in values if value})


@dataclass(frozen=True, slots=True)
class UsageDeps:
    """usage_store 为空时（没有数据库的装配，如部分单测）各方法报「未初始化」。"""

    catalog: ModelCatalogStore
    usage_store: UsageQueryStore | None = None
    references: ModelReferenceRegistry | None = None
    session: AsyncSession | None = None


class ModelHubUsage:
    """汇总、分组、趋势、明细四类查询；分组的名称在这里补。"""

    def __init__(self, deps: UsageDeps) -> None:
        self._deps = deps

    def _store(self) -> UsageQueryStore:
        if self._deps.usage_store is None:
            raise AppError(
                status_code=HTTPStatus.SERVICE_UNAVAILABLE,
                code="MODEL_HUB_UNINITIALIZED",
                title="模型中心服务尚未完成初始化",
                detail="用量查询没有装配数据库会话",
            )
        return self._deps.usage_store

    async def _labels(self, group_by: UsageGroupBy, keys: Sequence[str]) -> dict[str, str]:
        """路由的名称就是别名；知识库名问登记的引用源；用户名这一轮没有，留空。"""
        if not keys:
            return {}
        if group_by is UsageGroupBy.ROUTE:
            return {key: key for key in keys}
        if group_by is UsageGroupBy.KB:
            references, session = self._deps.references, self._deps.session
            if references is None or session is None:
                return {}
            return await references.describe(session, KB_LABEL_KIND, keys)
        return await self._store().describe(group_by, keys)

    async def summary(self, query: UsageQuery) -> UsageSummaryOut:
        totals = await self._store().summary(query)
        return UsageSummaryOut(**_totals_fields(totals), since=query.since, until=query.until)

    async def groups(
        self, query: UsageQuery, *, group_by: UsageGroupBy, limit: int
    ) -> UsageGroupsOut:
        data = await self._store().groups(query, group_by=group_by, limit=limit)
        labels = await self._labels(group_by, [item.key for item in data.items if item.key])
        items = [
            UsageGroupRowOut(
                **_totals_fields(item.totals), key=item.key, label=_name_of(labels, item.key)
            )
            for item in data.items
        ]
        others = UsageTotalsOut(**_totals_fields(data.others)) if data.others else None
        return UsageGroupsOut(group_by=group_by, items=items, others=others)

    async def trend(
        self, query: UsageQuery, *, granularity: UsageGranularity, tz: str
    ) -> UsageTrendOut:
        _check_trend(query, granularity, tz)
        points = await self._store().trend(query, granularity=granularity, tz=tz)
        return UsageTrendOut(
            granularity=granularity,
            tz=tz,
            points=[UsageTrendPointOut(**asdict(point)) for point in points],
        )

    async def records(
        self, query: UsageQuery, *, cursor: str | None, limit: int
    ) -> CursorPage[UsageRecordOut]:
        store = self._store()
        page = await store.records(query, cursor=cursor, limit=limit)
        items = page.items
        names = _RecordNames(
            models=await store.describe(UsageGroupBy.MODEL, _distinct([r.model_id for r in items])),
            providers=await store.describe(
                UsageGroupBy.PROVIDER, _distinct([r.provider_id for r in items])
            ),
            kbs=await self._labels(UsageGroupBy.KB, _distinct([r.kb_id for r in items])),
        )
        return CursorPage[UsageRecordOut](
            items=[_record_out(record, names) for record in items],
            next_cursor=page.next_cursor,
            has_more=page.has_more,
            total=page.total,
            total_capped=page.total_capped,
        )
