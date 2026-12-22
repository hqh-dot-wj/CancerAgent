"""定时同步（docs/design/toolhub-v1.md 3.4，归 B1）：worker 里的 sync_due_tools 调这里。

1. claim_due_tools 一个短事务取到期的工具（FOR UPDATE SKIP LOCKED），把 next_sync_at 推到租约结束
   后提交：别的 worker 取不到，进程中途退出的租约到了再被取到；
2. 每个工具：先读出连接（读完就结束事务，不在连服务时占着事务），连服务取列表，再开一个事务锁住
   工具行写结果。期间工具被改了配置（version 变了）、停用或删除的，这次的结果丢掉；
3. 有变化时写系统审计 toolhub.tool.sync（操作人是系统）和 outbox；取不到列表只记失败、间隔翻倍。

逐个同步是有意的：每个工具一个事务，一个失败不影响别的；一批最多 20 个，单个整体限时 15 秒。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta

from prometheus_client import CollectorRegistry
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.audit import ActorType, AuditActor, AuditEvent, SqlAuditSink
from app.core.config import Settings
from app.core.crypto import CryptoError, EnvelopeCipher
from app.core.errors import AppError
from app.core.outbox import enqueue_outbox_event
from app.core.utils import utcnow
from app.toolhub.admin.sync import (
    SyncChanges,
    apply_failure,
    changed_payload,
    sync_metrics,
    write_listing,
)
from app.toolhub.admin.tools_connect import (
    Connection,
    Discovery,
    DiscoveryError,
    check_url,
    discover,
    stored_connection,
)
from app.toolhub.enums import ToolStatus
from app.toolhub.repo.tools import claim_due_tools, get_tool, list_other_tool_names, lock_tool
from app.toolhub.tables import InstalledToolTable

__all__ = [
    "CLAIM_BATCH",
    "LEASE_SECONDS",
    "OPERATIONS_CHANGED_TOPIC",
    "SYNC_ACTION",
    "SyncRunnerDeps",
    "record_sync_failure",
    "run_due_syncs",
    "sync_one",
]

logger = logging.getLogger(__name__)

SYNC_ACTION = "toolhub.tool.sync"
OPERATIONS_CHANGED_TOPIC = "toolhub.operations.changed"
CLAIM_BATCH = 20
# 一批最多 20 个、每个最多 15 秒，租约留足一批的时间
LEASE_SECONDS = 600
_SYSTEM = AuditActor(None, ActorType.SYSTEM)
_DECRYPT_FAILED = "存着的地址或凭据解密失败，请重新设置连接"


@dataclass(frozen=True, slots=True)
class SyncRunnerDeps:
    settings: Settings
    session_factory: async_sessionmaker[AsyncSession]
    cipher: EnvelopeCipher
    registry: CollectorRegistry | None = None


@dataclass(frozen=True, slots=True)
class _Loaded:
    version: int
    connection: Connection | None  # 解密失败时为空
    tool_names: tuple[str, ...]


def _sync_event(tool: InstalledToolTable, changes: SyncChanges) -> AuditEvent:
    return AuditEvent(
        action=SYNC_ACTION,
        category="toolhub",
        resource_type="tool",
        resource_id=tool.id,
        resource_name=tool.name,
        summary=changes.summary(),
        actor=_SYSTEM,
    )


async def _load(deps: SyncRunnerDeps, tool_id: str) -> _Loaded | None:
    async with deps.session_factory() as session:
        tool = await get_tool(session, tool_id)
        if tool is None or tool.status != ToolStatus.ENABLED:
            return None
        try:
            connection: Connection | None = stored_connection(tool, deps.cipher)
        except CryptoError:
            connection = None
        names = await list_other_tool_names(session, exclude_id=tool.id)
        return _Loaded(tool.version, connection, names)


async def _fetch(deps: SyncRunnerDeps, loaded: _Loaded) -> Discovery | str:
    """取到的列表，或已脱敏的失败原因。"""
    if loaded.connection is None:
        return _DECRYPT_FAILED
    try:
        target = await check_url(loaded.connection.url, deps.settings)
        return await discover(
            loaded.connection, deps.settings, target=target, tool_names=loaded.tool_names
        )
    except DiscoveryError as exc:
        return str(exc)
    except AppError as exc:
        return exc.detail or exc.title


async def _save(deps: SyncRunnerDeps, tool_id: str, version: int, fetched: Discovery | str) -> str:
    async with deps.session_factory() as session:
        tool = await lock_tool(session, tool_id)
        if tool is None or tool.version != version or tool.status != ToolStatus.ENABLED:
            return "skipped"
        metrics = sync_metrics(deps.registry)
        if isinstance(fetched, str):
            apply_failure(tool, fetched, now=utcnow(), settings=deps.settings)
            await session.commit()
            if metrics is not None:
                metrics.record(tool_id, ok=False)
            return "failed"
        rows, changes = await write_listing(
            session, tool, fetched.facts, fetched.listing, now=utcnow(), settings=deps.settings
        )
        if changes.any:
            await SqlAuditSink(session).record(_sync_event(tool, changes))
            payload = changed_payload(tool.id, rows, changes)
            await enqueue_outbox_event(session, topic=OPERATIONS_CHANGED_TOPIC, payload=payload)
        await session.commit()
        if metrics is not None:
            metrics.record(tool_id, ok=True, changes=changes)
        return "synced"


async def sync_one(deps: SyncRunnerDeps, tool_id: str) -> str:
    """同步一个工具，返回 synced、failed 或 skipped（工具不在了、停用了、配置在这期间改了）。"""
    loaded = await _load(deps, tool_id)
    if loaded is None:
        return "skipped"
    fetched = await _fetch(deps, loaded)
    return await _save(deps, tool_id, loaded.version, fetched)


async def run_due_syncs(deps: SyncRunnerDeps) -> dict[str, int]:
    now = utcnow()
    async with deps.session_factory() as session:
        lease_until = now + timedelta(seconds=LEASE_SECONDS)
        tool_ids = await claim_due_tools(
            session, now=now, lease_until=lease_until, limit=CLAIM_BATCH
        )
        await session.commit()
    counts = {"synced": 0, "failed": 0, "skipped": 0}
    for tool_id in tool_ids:
        try:
            result = await sync_one(deps, tool_id)
        except Exception:
            # 一个工具出了程序错误不影响后面的；租约到了它会被再取到
            logger.exception("toolhub.sync_failed", extra={"tool_id": tool_id})
            result = "failed"
        counts[result] += 1
    return counts


async def record_sync_failure(deps: SyncRunnerDeps, tool_id: str, message: str) -> None:
    """手动同步失败：独立事务记下失败（请求随后按 502 回滚也不丢）。message 已脱敏。"""
    async with deps.session_factory() as session:
        tool = await lock_tool(session, tool_id)
        if tool is None:
            return
        apply_failure(tool, message, now=utcnow(), settings=deps.settings)
        await session.commit()
    metrics = sync_metrics(deps.registry)
    if metrics is not None:
        metrics.record(tool_id, ok=False)
