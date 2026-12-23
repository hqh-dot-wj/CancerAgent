"""同步状态和信任的元数据的读写，以及「太久没同步成功」的报警（docs/design/store-v1.md 6.3、6.4）。

审计的操作人都是系统。同步每个周期跑一次，所以失败只在从成功变成失败、或者失败的种类变了时记一条。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import ActorType, AuditActor, AuditEvent, AuditOutcome, SqlAuditSink
from app.core.config import Settings
from app.core.utils import utcnow
from app.toolhub.store_client.failures import StoreSyncFailedError
from app.toolhub.store_client.refresh import SNAPSHOT, TARGETS, TIMESTAMP, FetchedIndex, KnownIndex
from app.toolhub.store_tables import (
    SYNC_STATE_ID,
    StoreSyncStateTable,
    StoreTrustedMetadataTable,
)
from app.toolhub.tables import ERROR_MAX_LENGTH

__all__ = [
    "RECOVERED_ACTION",
    "REVOKED_ACTION",
    "STALE_ACTION",
    "SYNC_ACTION",
    "SyncStart",
    "is_stale",
    "load_start",
    "lock_state",
    "record_failure",
    "record_success",
    "system_event",
]

SYNC_ACTION = "toolhub.store.sync"
STALE_ACTION = "toolhub.store.stale"
RECOVERED_ACTION = "toolhub.store.recovered"
REVOKED_ACTION = "toolhub.package.revoked"
_SYSTEM = AuditActor(None, ActorType.SYSTEM)

_S = StoreSyncStateTable
_M = StoreTrustedMetadataTable


@dataclass(frozen=True, slots=True)
class SyncStart:
    """开始同步时库里的样子。写回前再比一次 last_attempt_at，见 sync.py。"""

    started_at: datetime
    last_attempt_at: datetime | None
    known: KnownIndex


def system_event(action: str, summary: Mapping[str, Any], **fields: Any) -> AuditEvent:
    """fields 是 AuditEvent 的其他字段。"""
    return AuditEvent(action=action, category="toolhub", summary=summary, actor=_SYSTEM, **fields)


async def load_start(session: AsyncSession) -> SyncStart:
    state = await session.get(_S, SYNC_STATE_ID)
    rows = (await session.execute(select(_M.role, _M.body))).all()
    known = KnownIndex(
        bodies={role: body for role, body in rows},
        catalog_sha256=state.catalog_sha256 if state else None,
        revocations_sha256=state.revocations_sha256 if state else None,
    )
    return SyncStart(utcnow(), state.last_attempt_at if state else None, known)


async def lock_state(session: AsyncSession) -> StoreSyncStateTable:
    """锁住唯一的一行，没有就先建；同时写状态的几方在这里排队。"""
    await session.execute(
        insert(_S).values(id=SYNC_STATE_ID, consecutive_failures=0).on_conflict_do_nothing()
    )
    stmt = select(_S).with_for_update().execution_options(populate_existing=True)
    return (await session.execute(stmt)).scalar_one()


def is_stale(state: StoreSyncStateTable, settings: Settings, now: datetime) -> bool:
    """连续 TOOLHUB_STORE_STALE_ALERT_HOURS 小时没同步成功。

    从没成功过的没有起点可算，按连续失败的次数乘同步周期估算。
    """
    limit = timedelta(hours=settings.toolhub_store_stale_alert_hours)
    if state.last_success_at is not None:
        return now - state.last_success_at >= limit
    period = timedelta(minutes=settings.toolhub_store_sync_minutes)
    return state.consecutive_failures * period >= limit


async def _save_metadata(session: AsyncSession, fetched: FetchedIndex, known: KnownIndex) -> None:
    """只写变了的角色：updated_at 跟着内容走，下载制品时靠它判断解析过的 targets 还能不能用。"""
    now = utcnow()
    changed = [
        {"role": role, "version": fetched.versions[role], "body": body, "updated_at": now}
        for role, body in fetched.bodies.items()
        if known.bodies.get(role) != body
    ]
    if not changed:
        return
    stmt = insert(_M).values(changed)
    await session.execute(
        stmt.on_conflict_do_update(
            index_elements=[_M.role],
            set_={
                "version": stmt.excluded.version,
                "body": stmt.excluded.body,
                "updated_at": stmt.excluded.updated_at,
            },
        )
    )


async def record_success(
    session: AsyncSession, state: StoreSyncStateTable, fetched: FetchedIndex, start: SyncStart
) -> None:
    await _save_metadata(session, fetched, start.known)
    if state.stale_since is not None:
        summary = {"stale_since": state.stale_since.isoformat()}
        await SqlAuditSink(session).record(system_event(RECOVERED_ACTION, summary))
    state.last_attempt_at = start.started_at
    state.last_success_at = utcnow()
    state.timestamp_version = fetched.versions[TIMESTAMP]
    state.snapshot_version = fetched.versions[SNAPSHOT]
    state.targets_version = fetched.versions[TARGETS]
    state.expires_at = fetched.expires_at
    state.catalog_sha256 = fetched.catalog_sha256
    state.revocations_sha256 = fetched.revocations_sha256
    state.consecutive_failures = 0
    state.last_error_code = None
    state.last_error_message = None
    state.stale_since = None


async def record_failure(
    session: AsyncSession,
    state: StoreSyncStateTable,
    failure: StoreSyncFailedError,
    *,
    start: SyncStart,
    settings: Settings,
) -> None:
    """只写状态：信任的元数据和目录保持上次成功时的样子。"""
    failed: dict[str, Any] = {"outcome": AuditOutcome.FAILURE, "error_code": failure.code.value}
    audit = SqlAuditSink(session)
    if state.last_error_code != failure.code:
        await audit.record(system_event(SYNC_ACTION, {"message": str(failure)}, **failed))
    state.last_attempt_at = start.started_at
    state.consecutive_failures += 1
    state.last_error_code = failure.code.value
    state.last_error_message = str(failure)[:ERROR_MAX_LENGTH]
    now = utcnow()
    if state.stale_since is None and is_stale(state, settings, now):
        state.stale_since = now
        last = state.last_success_at.isoformat() if state.last_success_at else None
        await audit.record(system_event(STALE_ACTION, {"last_success_at": last}, **failed))
