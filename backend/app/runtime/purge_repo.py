"""运行清理的数据访问（docs/design/agent-v1.md 第 11.5、28.5 节），只给 tasks.py 的清理任务用。

- 顶层的调试运行、任务型运行过了保留期删除；每个智能体只留最近 N 次顶层的调试运行；
- 子运行跟着父运行，不按自己的类型、时间、名额清理：父运行删掉以后，作为孤儿删除；
- 还在跑、暂停中的不删；
- 一条语句删一批，步骤随外键级联删除。函数只执行语句、不提交，事务由调用方管。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, Select, and_, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.agent.enums import AgentKind
from app.runtime.enums import RunStatus
from app.runtime.tables import RunTable

__all__ = ["delete_excess_debug_runs", "delete_expired_runs", "delete_orphan_child_runs"]

# 清理时不动：还可能有进程在写它们
_BUSY = (RunStatus.RUNNING.value, RunStatus.PAUSED.value)


async def _delete(session: AsyncSession, picked: Select[Any]) -> int:
    """删掉选出的这一批（还在跑的再排除一次）；返回删掉的条数。"""
    stmt = (
        delete(RunTable)
        .where(RunTable.id.in_(picked.scalar_subquery()), RunTable.status.not_in(_BUSY))
        .returning(RunTable.id)
    )
    return len((await session.execute(stmt)).scalars().all())


def _retained_kinds() -> ColumnElement[bool]:
    """顶层的调试运行和任务型运行。对话型正式运行跟随会话（M5），子运行跟着父运行，
    都不在这里删。"""
    return and_(
        RunTable.parent_run_id.is_(None),
        or_(RunTable.debug.is_(True), RunTable.kind == AgentKind.TASK.value),
    )


async def delete_expired_runs(session: AsyncSession, *, before: datetime, limit: int) -> int:
    """删一批 before 之前建的运行；返回删掉的条数。"""
    picked = (
        select(RunTable.id)
        .where(RunTable.created_at < before, _retained_kinds(), RunTable.status.not_in(_BUSY))
        .limit(limit)
    )
    return await _delete(session, picked)


async def delete_excess_debug_runs(session: AsyncSession, *, keep: int, limit: int) -> int:
    """每个智能体只留最近 keep 次顶层的调试运行，多出来的删一批；返回删掉的条数。

    子运行不排名、不占名额：目标智能体的主人自己的调试运行，不会被别处调用时建的子运行挤掉。
    """
    rank = (
        func.row_number()
        .over(
            partition_by=RunTable.agent_id,
            order_by=(RunTable.created_at.desc(), RunTable.id.desc()),
        )
        .label("rank")
    )
    top_debug = (RunTable.debug.is_(True), RunTable.parent_run_id.is_(None))
    ranked = select(RunTable.id, RunTable.status, rank).where(*top_debug).subquery()
    # 还在跑的排在前面也不删，也不占这一批的名额
    picked = (
        select(ranked.c.id).where(ranked.c.rank > keep, ranked.c.status.not_in(_BUSY)).limit(limit)
    )
    return await _delete(session, picked)


async def delete_orphan_child_runs(session: AsyncSession, *, limit: int) -> int:
    """删一批父运行已经不在的子运行；返回删掉的条数。

    调用链最多 2 层，不用递归：父运行删掉以后这里删子运行，孙运行等子运行删掉，
    下一批或下一次清理再删。
    """
    child, parent = aliased(RunTable), aliased(RunTable)
    has_parent = select(parent.id).where(parent.id == child.parent_run_id).exists()
    picked = (
        select(child.id)
        .where(child.parent_run_id.is_not(None), ~has_parent, child.status.not_in(_BUSY))
        .limit(limit)
    )
    return await _delete(session, picked)
