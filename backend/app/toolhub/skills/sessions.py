"""技能会话的工作区（docs/design/store-v1.md 10.1）：一个步骤的一次尝试，里面的技能共用一个。

- 脚本、导入按会话串行：Redis 锁 toolhub:skill:{session_key}，等锁最多等到运行的截止时刻；
- 快照在对象存储里，库里只记最新的一份和它的对象键，读、写都以这个键为准。写新的一份先传对象，再
  更新行，条件是 seq 没变：锁过期、Redis 丢了数据时两次执行会撞上，后写的那次不算数。对象键带一段
  随机的，撞上时各写各的；上传到一半被取消的，请求可能还会到，也只会写到自己的键上；
- 留最新的两份：读文件、导出不拿锁，正在读的那一份不会马上被删掉。更早的按目录列出来删，没人要的
  （晚到的上传留下的）也在里面；
- 每用一次，过期时间往后推：比等人确认、等人输入最长能等的时间多一天（session_retention）；运行结束
  时改成再留 24 小时；
- 没有配 Redis 或对象存储、读写出错，都抛 WorkspaceUnavailableError，原因只进日志；运行的剩余时间
  用完了抛 DeadlinePassedError。
"""

from __future__ import annotations

import asyncio
import logging
import math
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import timedelta

from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.locking import DistributedLockManager, LockAcquireError
from app.core.storage import skill_workspace_key, skill_workspace_prefix, skill_workspace_seq
from app.core.utils import utcnow
from app.toolhub.repo.skill_workspaces import (
    WorkspaceRecord,
    extend_workspace,
    load_workspace,
    release_workspaces,
    write_workspace,
)
from app.toolhub.service import ToolCallContext
from app.toolhub.skill_tables import SkillWorkspaceTable
from app.toolhub.skills.errors import DeadlinePassedError, WorkspaceUnavailableError
from app.toolhub.skills.objects import STORAGE_SECONDS, SkillObjects
from app.toolhub.skills.snapshot import Snapshot

__all__ = ["RELEASED_RETENTION", "SkillSessions", "lock_name", "session_retention"]

logger = logging.getLogger(__name__)

# 比最长的等待时间多留的。运行里全部待处理的都处理完才接着走，而各个分支不是同时停下来的：用技能的
# 分支先等，别的分支可能晚一点才开始等。只留一样长，恢复时工作区可能已经过期。一次运行最多跑
# 1 小时，一天足够
WAIT_MARGIN = timedelta(days=1)
RELEASED_RETENTION = timedelta(hours=24)
KEPT_SNAPSHOTS = 2
LOCK_RETRY_SECONDS = 0.2
# 独占期间除了跑脚本还要做的：读一份快照、写一份、列一遍目录、删旧的，各最多 STORAGE_SECONDS，再留
# 一份的时间给解压、打包和写库
WORKSPACE_SECONDS = 5 * STORAGE_SECONDS
SNAPSHOT_MEDIA_TYPE = "application/gzip"
_NO_REDIS = "没有配置 Redis，技能的工作区用不了"
_LOCK_FAILED = "暂时连不上 Redis，技能的工作区用不了"
_DATABASE_FAILED = "技能的工作区记录读写失败，请稍后再试"
_CHANGED = "工作区同时被另一次执行改了"


def _session_key(ctx: ToolCallContext) -> str:
    if not ctx.session_key:
        raise ValueError("技能的调用要带 session_key")
    return ctx.session_key


def lock_name(session_key: str) -> str:
    return f"toolhub:skill:{session_key}"


def session_retention(settings: Settings) -> timedelta:
    """没结束的运行，会话最后一次用到以后留多久。"""
    return timedelta(minutes=settings.runtime_pending_timeout_max_minutes) + WAIT_MARGIN


class SkillSessions:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        objects: SkillObjects,
        locks: DistributedLockManager | None,
        clock: Callable[[], float],
        retention: timedelta,
    ) -> None:
        self._session_factory = session_factory
        self._objects = objects
        self._locks = locks
        self._clock = clock
        self._retention = retention

    def _require_locks(self) -> DistributedLockManager:
        if self._locks is None:
            raise WorkspaceUnavailableError(_NO_REDIS)
        return self._locks

    def require_ready(self) -> None:
        """写工作区要 Redis 和对象存储都有；没有配的，趁早说清楚。"""
        self._require_locks()
        self._objects.require()

    # ------------------------------------------------------------ 时间和锁

    @asynccontextmanager
    async def within_deadline(self, ctx: ToolCallContext) -> AsyncIterator[None]:
        """里面的读写不能超过运行的剩余时间。"""
        try:
            async with asyncio.timeout(ctx.deadline - self._clock()):
                yield
        except TimeoutError as exc:
            raise DeadlinePassedError from exc

    @asynccontextmanager
    async def exclusive(
        self, ctx: ToolCallContext, *, running_seconds: float = 0.0
    ) -> AsyncIterator[None]:
        """独占这个会话。running_seconds 是里面跑脚本最多要多久：锁的时长要盖过全部工作，到时它会
        自己放开。"""
        name = lock_name(_session_key(ctx))
        lock = self._require_locks().acquire(
            name,
            ttl_seconds=math.ceil(running_seconds + WORKSPACE_SECONDS),
            wait_timeout_seconds=ctx.deadline - self._clock(),
            retry_interval_seconds=LOCK_RETRY_SECONDS,
        )
        try:
            await lock.__aenter__()
        except LockAcquireError as exc:
            raise DeadlinePassedError from exc
        except (RedisError, OSError) as exc:
            logger.error("toolhub.skill.lock_failed", exc_info=True)
            raise WorkspaceUnavailableError(_LOCK_FAILED) from exc
        try:
            yield
        finally:
            await self._unlock(lock)

    async def _unlock(self, lock: AbstractAsyncContextManager[str]) -> None:
        """放不开锁不影响已经做完的事：到时间它自己会过期。"""
        try:
            await lock.__aexit__(None, None, None)
        except (RedisError, OSError):
            logger.warning("toolhub.skill.unlock_failed", exc_info=True)

    # ------------------------------------------------------------ 快照

    @asynccontextmanager
    async def _database(self) -> AsyncIterator[AsyncSession]:
        """短会话，没出错就提交。"""
        try:
            async with self._session_factory() as session:
                yield session
                await session.commit()
        except SQLAlchemyError as exc:
            logger.error("toolhub.skill.workspace_row_failed", exc_info=True)
            raise WorkspaceUnavailableError(_DATABASE_FAILED) from exc

    async def latest(self, ctx: ToolCallContext) -> SkillWorkspaceTable | None:
        """最新的一份；这个会话还没有写过工作区时为 None。"""
        async with self._database() as session:
            return await load_workspace(session, ctx.run_id, _session_key(ctx))

    async def read(self, workspace: SkillWorkspaceTable | None) -> bytes:
        """快照的内容；还没有的是空的。"""
        return b"" if workspace is None else await self._objects.read(workspace.object_key)

    async def save(
        self, ctx: ToolCallContext, previous: SkillWorkspaceTable | None, snapshot: Snapshot
    ) -> None:
        """存成新的一份，previous 是这次执行开始时读到的那一份。"""
        used = 0 if previous is None else previous.seq
        record = self._next_record(ctx, used + 1, snapshot)
        key, written = record.object_key, False
        try:
            await self._objects.write(key, snapshot.data, media_type=SNAPSHOT_MEDIA_TYPE)
            written = await self._write_row(record, used)
        finally:
            if not written:  # 出错的、被别人抢先的、写到一半被取消的
                await self._discard_unused(ctx, record)
        if not written:
            raise WorkspaceUnavailableError(_CHANGED)
        await self._discard_old(record)

    async def _write_row(self, record: WorkspaceRecord, previous_seq: int) -> bool:
        """提交了才算写成。"""
        async with self._database() as session:
            written = await write_workspace(session, record, previous_seq=previous_seq)
        return written

    def _next_record(self, ctx: ToolCallContext, seq: int, snapshot: Snapshot) -> WorkspaceRecord:
        now = utcnow()
        return WorkspaceRecord(
            session_key=ctx.session_key,
            run_id=ctx.run_id,
            seq=seq,
            object_key=skill_workspace_key(ctx.run_id, ctx.session_key, seq, uuid.uuid4().hex),
            size=len(snapshot.data),
            file_count=snapshot.file_count,
            updated_at=now,
            expires_at=now + self._retention,
        )

    async def _discard_unused(self, ctx: ToolCallContext, record: WorkspaceRecord) -> None:
        """行没写成，刚传的对象没人用了。库里记的就是它时不删：其实已经提交了，只是没收到答复。查不了
        库的留着，等会话过期时一起删；这里不抛，免得盖掉取消。"""
        try:
            current = await self.latest(ctx)
        except WorkspaceUnavailableError:
            return
        if current is None or current.object_key != record.object_key:
            await self._objects.discard([record.object_key])

    async def _discard_old(self, record: WorkspaceRecord) -> None:
        """只留最新的两份。前一份的键库里没有记，按目录列出来看序号。"""
        last = record.seq - KEPT_SNAPSHOTS
        if last < 1:
            return

        def outdated(key: str) -> bool:
            seq = skill_workspace_seq(key)
            return seq is not None and seq <= last

        prefix = skill_workspace_prefix(record.run_id, record.session_key)
        await self._objects.discard_from(prefix, outdated)

    async def extend(self, workspace: SkillWorkspaceTable) -> None:
        """用到了、但内容没变：过期时间照样往后推。推不了只影响保留多久，已经记过日志。"""
        until = utcnow() + self._retention
        try:
            async with self._database() as session:
                await extend_workspace(
                    session, workspace.session_key, seq=workspace.seq, until=until
                )
        except WorkspaceUnavailableError:
            return

    async def release(self, run_id: str) -> None:
        """运行结束了：它的会话再留 24 小时给执行详情看。改不了的到原来的时间才过期，只记日志。"""
        until = utcnow() + RELEASED_RETENTION
        try:
            async with self._database() as session:
                await release_workspaces(session, run_id, until=until)
        except WorkspaceUnavailableError:
            return
