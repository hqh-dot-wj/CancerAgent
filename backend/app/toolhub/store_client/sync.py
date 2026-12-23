"""同步仓库的签名索引、目录和吊销清单（docs/design/store-v1.md 6.2、6.5）。

beat 每分钟投递一次，没到周期的直接返回。同一时间只有一个同步：Redis 锁 toolhub:store:sync。

- 联网和校验在线程里做完（refresh.py），再开一个事务写回信任的元数据、目录、状态和吊销；
- 任何一步失败，信任的元数据和目录都不动，只写状态（state.py）；
- 写回前核对 last_attempt_at 还是开始时的那个。变了说明这期间别人写过：锁过期后又跑了一次同步，或者
  运维执行了 store reset-trust。这次的结果作废，免得旧的盖掉新的。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum

import anyio.to_thread
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.locking import LockAcquireError
from app.core.redis import RedisManager
from app.core.utils import utcnow
from app.toolhub.enums import StoreSyncError
from app.toolhub.execution.egress import TargetNotAllowedError
from app.toolhub.repo.store import get_sync_state
from app.toolhub.store_client.catalog import replace_catalog
from app.toolhub.store_client.failures import StoreSyncFailedError
from app.toolhub.store_client.fetcher import check_access, store_urls
from app.toolhub.store_client.refresh import FetchedIndex, KnownIndex, fetch_index
from app.toolhub.store_client.revocations import revoke_installed
from app.toolhub.store_client.state import (
    SyncStart,
    load_start,
    lock_state,
    record_failure,
    record_success,
)

__all__ = ["SYNC_LOCK", "StoreSyncDeps", "SyncOutcome", "run_store_sync"]

logger = logging.getLogger(__name__)

SYNC_LOCK = "toolhub:store:sync"
LOCK_TTL_SECONDS = 300
# beat 每分钟投递，两次任务的间隔会抖动几秒：不留余量的话，常常差一点没到周期，要再等一分钟
_DUE_TOLERANCE = timedelta(seconds=30)


class SyncOutcome(StrEnum):
    """一次任务的结果，进 Celery 结果便于排查。"""

    DISABLED = "disabled"  # 没启用仓库
    NOT_DUE = "not_due"  # 还没到下一次同步的时间
    BUSY = "busy"  # 另一次同步正在跑
    SUCCEEDED = "succeeded"
    FAILED = "failed"  # 原因在 store_sync_state 里


@dataclass(frozen=True, slots=True)
class StoreSyncDeps:
    settings: Settings
    session_factory: async_sessionmaker[AsyncSession]
    redis: RedisManager


async def run_store_sync(deps: StoreSyncDeps, *, force: bool) -> SyncOutcome:
    """force 为假时，离上次尝试不到 TOOLHUB_STORE_SYNC_MINUTES 就不同步。"""
    if not deps.settings.toolhub_store_enabled:
        return SyncOutcome.DISABLED
    if not force and not await _is_due(deps):
        return SyncOutcome.NOT_DUE
    try:
        async with deps.redis.locks.acquire(SYNC_LOCK, ttl_seconds=LOCK_TTL_SECONDS):
            return await _sync(deps)
    except LockAcquireError:
        return SyncOutcome.BUSY


async def _is_due(deps: StoreSyncDeps) -> bool:
    async with deps.session_factory() as session:
        state = await get_sync_state(session)
    if state is None or state.last_attempt_at is None:
        return True
    period = timedelta(minutes=deps.settings.toolhub_store_sync_minutes)
    return utcnow() - state.last_attempt_at >= period - _DUE_TOLERANCE


async def _sync(deps: StoreSyncDeps) -> SyncOutcome:
    async with deps.session_factory() as session:
        start = await load_start(session)
    try:
        fetched = await _fetch(deps.settings, start.known)
        return await _save(deps, fetched, start)
    except StoreSyncFailedError as failure:
        logger.warning("toolhub.store.sync_failed", extra={"code": failure.code}, exc_info=True)
        return await _save_failure(deps, failure, start)


async def _fetch(settings: Settings, known: KnownIndex) -> FetchedIndex:
    try:
        access = await check_access(settings, *store_urls(settings))
    except TargetNotAllowedError as exc:
        raise StoreSyncFailedError(
            StoreSyncError.STORE_UNREACHABLE, f"仓库的地址不能访问：{exc}"
        ) from exc
    return await anyio.to_thread.run_sync(fetch_index, settings, access, known)


async def _save(deps: StoreSyncDeps, fetched: FetchedIndex, start: SyncStart) -> SyncOutcome:
    async with deps.session_factory() as session:
        state = await lock_state(session)
        if state.last_attempt_at != start.last_attempt_at:
            return SyncOutcome.BUSY
        await record_success(session, state, fetched, start)
        if fetched.rows is not None:
            await replace_catalog(session, fetched.rows)
        revoked = await revoke_installed(session)
        await session.commit()
    if revoked:
        logger.warning("toolhub.store.revoked", extra={"versions": revoked})
    return SyncOutcome.SUCCEEDED


async def _save_failure(
    deps: StoreSyncDeps, failure: StoreSyncFailedError, start: SyncStart
) -> SyncOutcome:
    async with deps.session_factory() as session:
        state = await lock_state(session)
        if state.last_attempt_at != start.last_attempt_at:
            return SyncOutcome.BUSY
        await record_failure(session, state, failure, start=start, settings=deps.settings)
        await session.commit()
    return SyncOutcome.FAILED
