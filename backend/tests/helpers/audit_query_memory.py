"""内存版审计查询端口：单测里替换 get_audit_query_store / get_audit_export_source。

筛选、排序、键集与 total 上限的语义与 SqlAuditQueryStore 一致（SQL 版由集成测试覆盖）；
分批导出直接复用生产代码的 iter_audit_log_batches，只把「读一批」换成内存实现。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from typing import Any

from app.core.pagination import TOTAL_COUNT_CAP, CursorPayload
from app.iam.audit_query import (
    AuditLogFilter,
    AuditLogRecord,
    iter_audit_log_batches,
    parse_audit_cursor,
)
from app.iam.ports import Page, PageRequest

DEFAULT_AT = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
DEFAULT_EXPORT_BATCH_SIZE = 2


def make_audit_record(**overrides: Any) -> AuditLogRecord:
    """构造一条审计记录；未给出的字段取一条普通的成功操作。"""
    values: dict[str, Any] = {
        "id": str(uuid.uuid4()),
        "at": DEFAULT_AT,
        "actor_id": "u_admin",
        "actor_type": "user",
        "actor_name": "管理员",
        "action": "iam.user.create",
        "category": "iam",
        "outcome": "success",
        "error_code": None,
        "resource_type": None,
        "resource_id": None,
        "resource_name": None,
        "summary": {},
        "ip": "10.0.0.1",
        "user_agent": "pytest",
        "request_id": None,
        "trace_id": None,
    }
    values.update(overrides)
    return AuditLogRecord(**values)


def sort_key(record: AuditLogRecord) -> tuple[datetime, uuid.UUID]:
    """与 SQL 的 ORDER BY at, id 一致（uuid 按字节序比较）。"""
    return record.at, uuid.UUID(record.id)


def _actor_matches(record: AuditLogRecord, actor: str) -> bool:
    name = (record.actor_name or "").casefold()
    return actor.casefold() in name or record.actor_id == actor


def matches(record: AuditLogRecord, filters: AuditLogFilter) -> bool:
    exact = (
        (record.category, filters.category),
        (record.action, filters.action),
        (record.outcome, filters.outcome),
        (record.resource_type, filters.resource_type),
        (record.resource_id, filters.resource_id),
    )
    if any(expected is not None and actual != expected for actual, expected in exact):
        return False
    if filters.actor and not _actor_matches(record, filters.actor):
        return False
    if filters.since is not None and record.at < filters.since:
        return False
    return filters.until is None or record.at < filters.until


def _after(records: list[AuditLogRecord], after: CursorPayload | None) -> list[AuditLogRecord]:
    if after is None:
        return records
    boundary = parse_audit_cursor(after)
    return [record for record in records if sort_key(record) < boundary]


@dataclass
class InMemoryAuditQueryStore:
    """seen_filters 记录每次查询收到的筛选条件，便于断言接口层的参数解析。"""

    records: list[AuditLogRecord] = field(default_factory=list)
    total_cap: int = TOTAL_COUNT_CAP
    seen_filters: list[AuditLogFilter] = field(default_factory=list)

    async def list_audit_logs(
        self, filters: AuditLogFilter, page: PageRequest
    ) -> Page[AuditLogRecord]:
        self.seen_filters.append(filters)
        matched = self._sorted_matches(filters)
        window = _after(matched, page.after)[: page.limit + 1]
        return Page(
            items=window[: page.limit],
            has_more=len(window) > page.limit,
            total=min(len(matched), self.total_cap),
            total_capped=len(matched) > self.total_cap,
        )

    async def list_audit_log_batch(
        self, filters: AuditLogFilter, *, after: CursorPayload | None, limit: int
    ) -> list[AuditLogRecord]:
        self.seen_filters.append(filters)
        return _after(self._sorted_matches(filters), after)[:limit]

    def _sorted_matches(self, filters: AuditLogFilter) -> list[AuditLogRecord]:
        hits = [record for record in self.records if matches(record, filters)]
        return sorted(hits, key=sort_key, reverse=True)


@dataclass
class InMemoryAuditExportSource:
    """calls 记录每次导出收到的（筛选条件, 行数上限）。"""

    store: InMemoryAuditQueryStore
    batch_size: int = DEFAULT_EXPORT_BATCH_SIZE
    calls: list[tuple[AuditLogFilter, int]] = field(default_factory=list)

    def stream_audit_logs(
        self, filters: AuditLogFilter, *, max_rows: int
    ) -> AsyncIterator[list[AuditLogRecord]]:
        self.calls.append((filters, max_rows))
        reader = partial(self._read_batch, filters)
        return iter_audit_log_batches(reader, max_rows=max_rows, batch_size=self.batch_size)

    async def _read_batch(
        self, filters: AuditLogFilter, after: CursorPayload | None, limit: int
    ) -> list[AuditLogRecord]:
        return await self.store.list_audit_log_batch(filters, after=after, limit=limit)
