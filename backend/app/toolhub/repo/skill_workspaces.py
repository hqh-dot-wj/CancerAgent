"""技能会话在库里的行（docs/design/store-v1.md 10.1）。函数只执行语句、不提交，事务由调用方管。

写新的一份快照、清理时删行，都带着读到的 seq 做条件：期间被别人写过的不动。
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import delete, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.toolhub.skill_tables import SkillWorkspaceTable

__all__ = [
    "WorkspaceRecord",
    "delete_expired_workspaces",
    "extend_workspace",
    "list_expired_workspaces",
    "load_workspace",
    "release_workspaces",
    "write_workspace",
]

_W = SkillWorkspaceTable


@dataclass(frozen=True, slots=True)
class WorkspaceRecord:
    """新写的一份快照，字段同 skill_workspace 的列。"""

    session_key: str
    run_id: str
    seq: int
    object_key: str
    size: int
    file_count: int
    updated_at: datetime
    expires_at: datetime


async def load_workspace(
    session: AsyncSession, run_id: str, session_key: str
) -> SkillWorkspaceTable | None:
    """会话最新的一份；还没有写过时为 None。"""
    stmt = select(_W).where(_W.session_key == session_key, _W.run_id == run_id)
    return (await session.execute(stmt)).scalar_one_or_none()


async def write_workspace(
    session: AsyncSession, record: WorkspaceRecord, *, previous_seq: int
) -> bool:
    """previous_seq 为 0 是第一份。库里的 seq 已经不是它时不写，返回 False。"""
    values = dataclasses.asdict(record)
    if previous_seq == 0:
        first = insert(_W).values(values).on_conflict_do_nothing(index_elements=[_W.session_key])
        created = await session.execute(first.returning(_W.seq))
        return created.scalar_one_or_none() is not None
    unchanged = (
        _W.session_key == record.session_key,
        _W.run_id == record.run_id,
        _W.seq == previous_seq,
    )
    updated = await session.execute(update(_W).where(*unchanged).values(values).returning(_W.seq))
    return updated.scalar_one_or_none() is not None


async def extend_workspace(
    session: AsyncSession, session_key: str, *, seq: int, until: datetime
) -> None:
    """用到了、但没有写新的一份：只把过期时间往后推。"""
    unchanged = (_W.session_key == session_key, _W.seq == seq, _W.expires_at < until)
    await session.execute(update(_W).where(*unchanged).values(expires_at=until))


async def release_workspaces(session: AsyncSession, run_id: str, *, until: datetime) -> None:
    """这次运行的会话最多留到 until；本来更早过期的不往后延。"""
    later = (_W.run_id == run_id, _W.expires_at > until)
    await session.execute(update(_W).where(*later).values(expires_at=until))


# ---------------------------------------------------------------- 清理


async def list_expired_workspaces(
    session: AsyncSession, *, now: datetime, after: SkillWorkspaceTable | None, limit: int
) -> Sequence[SkillWorkspaceTable]:
    """过期的一批，按过期时间排；after 是上一批的最后一行，删不掉的不会在同一次清理里反复取到。"""
    position = tuple_(_W.expires_at, _W.session_key)
    stmt = select(_W).where(_W.expires_at <= now).order_by(_W.expires_at, _W.session_key)
    if after is not None:
        stmt = stmt.where(position > tuple_(after.expires_at, after.session_key))
    return (await session.execute(stmt.limit(limit))).scalars().all()


async def delete_expired_workspaces(
    session: AsyncSession, rows: Sequence[SkillWorkspaceTable], *, now: datetime
) -> int:
    """删掉其中 seq 没变、还是过期的；返回删掉的行数。"""
    seen = [(row.session_key, row.seq) for row in rows]
    unchanged = (tuple_(_W.session_key, _W.seq).in_(seen), _W.expires_at <= now)
    stmt = delete(_W).where(*unchanged).returning(_W.session_key)
    return len((await session.execute(stmt)).scalars().all())
