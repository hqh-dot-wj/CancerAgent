"""同步操作列表（docs/design/toolhub-v1.md 3.3、3.4，归 B1）：比对、写库、间隔、指标。

- 比对（diff_operations，纯函数）：新出现的插入（启用、待复核、副作用按 annotations）；列表里有的
  更新 current_*、position、warnings、last_seen_at，再按哈希重算状态（等于 approved_hash 就是
  approved，从没复核过是 pending，其余 changed）；列表里没有的记为 removed。消失后又回来的算新增；
- 写库（write_listing）：先锁住这个工具的操作行再比对，和复核互斥；整次比对在调用方的一个事务里；
- 间隔：成功时 ttlMs 夹在 [TOOLHUB_SYNC_MIN_INTERVAL_SECONDS, …MAX…] 之间，没给用默认值；失败时
  默认间隔按连续失败次数翻倍，最长取上限；都加 ±TOOLHUB_SYNC_JITTER_RATIO 的随机抖动；
- 指标：ap_toolhub_sync_total{status}、ap_toolhub_operation_changes_total{tool_id, kind}，
  挂在传进来的注册表上（api 进程是 TelemetryManager 的；没有注册表就不记）。
"""

from __future__ import annotations

import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from prometheus_client import CollectorRegistry, Counter
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.toolhub.enums import ReviewStatus, SideEffectSource, SyncStatus
from app.toolhub.mcp.discovery import NormalizedOperation, ServerFacts, ToolListing
from app.toolhub.repo.tools import lock_operations
from app.toolhub.tables import (
    ERROR_MAX_LENGTH,
    PROTOCOL_VERSION_MAX_LENGTH,
    InstalledToolTable,
    ToolOperationTable,
)

__all__ = [
    "OperationChoice",
    "SyncChanges",
    "SyncMetrics",
    "apply_failure",
    "apply_success",
    "changed_payload",
    "diff_operations",
    "new_operation_row",
    "next_interval_seconds",
    "review_status_for",
    "sync_metrics",
    "write_listing",
]

_MS_PER_SECOND = 1000
_RANDOM = secrets.SystemRandom()
_ELLIPSIS = "…"


@dataclass(frozen=True, slots=True)
class SyncChanges:
    added: tuple[str, ...] = ()
    changed: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()

    @property
    def any(self) -> bool:
        return bool(self.added or self.changed or self.removed)

    def counts(self) -> dict[str, int]:
        return {
            "added": len(self.added),
            "changed": len(self.changed),
            "removed": len(self.removed),
        }

    def summary(self) -> dict[str, Any]:
        """审计 toolhub.tool.sync 的摘要：数量和操作名。"""
        return {
            **self.counts(),
            "added_operations": list(self.added),
            "changed_operations": list(self.changed),
            "removed_operations": list(self.removed),
        }


@dataclass(frozen=True, slots=True)
class OperationChoice:
    """注册时管理员对一个操作的选择；哈希和注册时取到的一致才直接复核通过（3.3）。"""

    definition_hash: str
    enabled: bool
    side_effect: bool


def review_status_for(current_hash: str, approved_hash: str | None) -> ReviewStatus:
    if approved_hash is None:
        return ReviewStatus.PENDING
    return ReviewStatus.APPROVED if current_hash == approved_hash else ReviewStatus.CHANGED


def new_operation_row(
    tool_id: str,
    operation: NormalizedOperation,
    *,
    now: datetime,
    choice: OperationChoice | None = None,
    approved_by: str | None = None,
) -> ToolOperationTable:
    """新操作的行。choice 的哈希和当前定义一致时按管理员的选择复核通过，否则待复核。"""
    approved = choice is not None and choice.definition_hash == operation.definition_hash
    side_effect = choice.side_effect if approved and choice is not None else operation.side_effect
    by_admin = approved and side_effect != operation.side_effect
    return ToolOperationTable(
        tool_id=tool_id,
        name=operation.name,
        position=operation.position,
        current_definition=operation.definition,
        current_hash=operation.definition_hash,
        approved_definition=operation.definition if approved else None,
        approved_hash=operation.definition_hash if approved else None,
        approved_at=now if approved else None,
        approved_by=approved_by if approved else None,
        review_status=(ReviewStatus.APPROVED if approved else ReviewStatus.PENDING).value,
        enabled=choice.enabled if choice is not None else True,
        side_effect=side_effect,
        side_effect_source=(
            SideEffectSource.ADMIN if by_admin else SideEffectSource.ANNOTATION
        ).value,
        warnings=list(operation.warnings),
        first_seen_at=now,
        last_seen_at=now,
    )


def _refresh(row: ToolOperationTable, operation: NormalizedOperation, now: datetime) -> str | None:
    """更新一个列表里有的操作；返回它算新增（消失后回来）、变更，还是没变（None）。"""
    came_back = row.review_status == ReviewStatus.REMOVED.value
    definition_changed = row.current_hash != operation.definition_hash
    if definition_changed:
        row.current_definition = operation.definition
        row.current_hash = operation.definition_hash
    row.position = operation.position
    row.warnings = list(operation.warnings)
    row.last_seen_at = now
    row.review_status = review_status_for(row.current_hash, row.approved_hash).value
    if came_back:
        return "added"
    return "changed" if definition_changed else None


def diff_operations(
    tool_id: str,
    existing: Sequence[ToolOperationTable],
    listing: ToolListing,
    *,
    now: datetime,
) -> tuple[list[ToolOperationTable], SyncChanges]:
    """按 3.4 的比对表改 existing 里的行（原地），返回要插入的新行和变化。"""
    by_name = {row.name: row for row in existing}
    new_rows: list[ToolOperationTable] = []
    kinds: dict[str, list[str]] = {"added": [], "changed": []}
    for operation in listing.operations:
        row = by_name.get(operation.name)
        if row is None:
            new_rows.append(new_operation_row(tool_id, operation, now=now))
            kinds["added"].append(operation.name)
            continue
        kind = _refresh(row, operation, now)
        if kind is not None:
            kinds[kind].append(operation.name)
    listed = {operation.name for operation in listing.operations}
    gone = [
        row
        for row in existing
        if row.name not in listed and row.review_status != ReviewStatus.REMOVED
    ]
    for row in gone:
        row.review_status = ReviewStatus.REMOVED.value
    changes = SyncChanges(
        added=tuple(kinds["added"]),
        changed=tuple(kinds["changed"]),
        removed=tuple(sorted(row.name for row in gone)),
    )
    return new_rows, changes


def changed_payload(
    tool_id: str, rows: Sequence[ToolOperationTable], changes: SyncChanges
) -> dict[str, Any]:
    """outbox toolhub.operations.changed：变了的操作和它们现在的复核状态。"""
    names = {*changes.added, *changes.changed, *changes.removed}
    operations = [
        {"name": row.name, "review_status": row.review_status}
        for row in sorted(rows, key=lambda item: item.name)
        if row.name in names
    ]
    return {"tool_id": tool_id, "operations": operations}


# ---------------------------------------------------------------- 工具上的同步状态


def next_interval_seconds(settings: Settings, *, ttl_ms: int | None, failures: int) -> float:
    default = float(settings.toolhub_sync_default_interval_seconds)
    low = float(settings.toolhub_sync_min_interval_seconds)
    high = float(settings.toolhub_sync_max_interval_seconds)
    if failures > 0:
        base = min(default * 2.0**failures, high)
    else:
        wanted = ttl_ms / _MS_PER_SECOND if ttl_ms else default
        base = min(max(wanted, low), high)
    ratio = settings.toolhub_sync_jitter_ratio
    return base * (1.0 + _RANDOM.uniform(-ratio, ratio))


def apply_success(
    tool: InstalledToolTable,
    facts: ServerFacts,
    listing: ToolListing,
    *,
    now: datetime,
    settings: Settings,
) -> None:
    tool.protocol_version = facts.protocol_version[:PROTOCOL_VERSION_MAX_LENGTH]
    tool.server_info = facts.server_info
    tool.server_discovery = facts.server_discovery
    tool.sync_status = SyncStatus.OK.value
    tool.sync_warnings = list(listing.warnings)
    tool.sync_failures = 0
    tool.last_sync_error = None
    tool.last_synced_at = now
    interval = next_interval_seconds(settings, ttl_ms=listing.ttl_ms, failures=0)
    tool.next_sync_at = now + timedelta(seconds=interval)


def apply_failure(
    tool: InstalledToolTable, message: str, *, now: datetime, settings: Settings
) -> None:
    """取不到列表：操作的状态不动，下次同步的间隔翻倍。message 已脱敏。"""
    tool.sync_failures += 1
    tool.sync_status = SyncStatus.FAILED.value
    if len(message) > ERROR_MAX_LENGTH:
        message = message[: ERROR_MAX_LENGTH - 1] + _ELLIPSIS
    tool.last_sync_error = message
    interval = next_interval_seconds(settings, ttl_ms=None, failures=tool.sync_failures)
    tool.next_sync_at = now + timedelta(seconds=interval)


async def write_listing(
    session: AsyncSession,
    tool: InstalledToolTable,
    facts: ServerFacts,
    listing: ToolListing,
    *,
    now: datetime,
    settings: Settings,
) -> tuple[list[ToolOperationTable], SyncChanges]:
    """锁住操作行、比对、写回；返回这个工具现在的全部操作和变化。不提交。"""
    rows = await lock_operations(session, tool.id)
    new_rows, changes = diff_operations(tool.id, rows, listing, now=now)
    session.add_all(new_rows)
    apply_success(tool, facts, listing, now=now, settings=settings)
    await session.flush()
    return [*rows, *new_rows], changes


# ---------------------------------------------------------------- 指标


@dataclass(frozen=True, slots=True)
class SyncMetrics:
    syncs: Counter
    changes: Counter

    def record(self, tool_id: str, *, ok: bool, changes: SyncChanges | None = None) -> None:
        self.syncs.labels(status="ok" if ok else "failed").inc()
        for kind, count in (changes.counts() if changes is not None else {}).items():
            if count:
                self.changes.labels(tool_id=tool_id, kind=kind).inc(count)


_METRICS: dict[int, tuple[CollectorRegistry, SyncMetrics]] = {}


def sync_metrics(registry: CollectorRegistry | None) -> SyncMetrics | None:
    """同一个注册表只登记一次；TelemetryManager 以后自己定义这两个指标时这里改成取它的。"""
    if registry is None:
        return None
    cached = _METRICS.get(id(registry))
    if cached is not None and cached[0] is registry:
        return cached[1]
    metrics = SyncMetrics(
        syncs=Counter(
            "ap_toolhub_sync_total", "工具中心同步操作列表的次数", ["status"], registry=registry
        ),
        changes=Counter(
            "ap_toolhub_operation_changes_total",
            "同步发现的操作定义变化",
            ["tool_id", "kind"],
            registry=registry,
        ),
    )
    _METRICS[id(registry)] = (registry, metrics)
    return metrics
