"""清理过期的技能会话（docs/design/store-v1.md 10.1），app.toolhub.tasks.purge_skill_workspaces
每小时一次。

- 先按前缀删掉会话的全部快照，再删行：行先没了，就没人知道该删哪些对象；
- 对象没删干净的行留着，下个小时再来；一整批都没删成，多半是对象存储连不上，这次就不接着试了；
- 分批，删对象时不开着事务。行按读到的 seq 和过期时间加条件删，这期间又被用到的不动。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.storage import skill_workspace_prefix
from app.core.utils import gather_bounded
from app.toolhub.repo.skill_workspaces import delete_expired_workspaces, list_expired_workspaces
from app.toolhub.skill_tables import SkillWorkspaceTable
from app.toolhub.skills.objects import SkillObjects

__all__ = ["BATCHES_MAX", "BATCH_SIZE", "PurgeReport", "purge_expired_sessions"]

BATCH_SIZE = 50
BATCHES_MAX = 100
_CONCURRENCY = 8

type _SessionFactory = async_sessionmaker[AsyncSession]


@dataclass(frozen=True, slots=True)
class PurgeReport:
    purged: int  # 删掉的会话
    left: int  # 快照没删干净、留到下一次的


async def _expired(
    factory: _SessionFactory, now: datetime, after: SkillWorkspaceTable | None
) -> Sequence[SkillWorkspaceTable]:
    async with factory() as session:
        return await list_expired_workspaces(session, now=now, after=after, limit=BATCH_SIZE)


async def _cleared(
    objects: SkillObjects, rows: Sequence[SkillWorkspaceTable]
) -> list[SkillWorkspaceTable]:
    """快照已经删干净的行。"""
    prefixes = [skill_workspace_prefix(row.run_id, row.session_key) for row in rows]
    done = await gather_bounded(prefixes, objects.clear, concurrency=_CONCURRENCY)
    return [row for row, clean in zip(rows, done, strict=True) if clean]


async def _delete_rows(
    factory: _SessionFactory, rows: Sequence[SkillWorkspaceTable], now: datetime
) -> int:
    async with factory() as session:
        deleted = await delete_expired_workspaces(session, rows, now=now)
        await session.commit()
    return deleted


async def purge_expired_sessions(
    factory: _SessionFactory, objects: SkillObjects, *, now: datetime
) -> PurgeReport:
    purged = left = 0
    last: SkillWorkspaceTable | None = None
    for _ in range(BATCHES_MAX):
        rows = await _expired(factory, now, last)
        cleared = await _cleared(objects, rows)
        left += len(rows) - len(cleared)
        if not cleared:
            break
        purged += await _delete_rows(factory, cleared, now)
        last = rows[-1]
    return PurgeReport(purged, left)
