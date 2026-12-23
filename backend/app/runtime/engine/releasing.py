"""运行结束时放开技能的工作区（docs/design/store-v1.md 10.1）。

放开以后 toolhub 再留 24 小时给执行详情看，之后由它自己的任务清理；没放开的，工作区到期也会清掉。
所以这里出错只记日志，而且总在写好终态、发出事件以后才调：不影响运行的结果，也不拖慢页面。
只有图里用了技能的运行才调。
"""

from __future__ import annotations

import logging
import uuid
from typing import TYPE_CHECKING

from app.agent.dsl import AgentNode, Graph, SkillNode
from app.runtime.enums import TERMINAL_RUN_STATUSES, RunStatus
from app.runtime.snapshots import run_snapshot
from app.runtime.tables import RunTable
from app.toolhub.service import ToolhubService

if TYPE_CHECKING:
    from app.runtime.engine import EngineDeps

__all__ = ["release_ended", "release_sessions", "uses_skills"]

logger = logging.getLogger("app.runtime.engine")


def uses_skills(graph: Graph) -> bool:
    """有技能节点，或者有绑了技能的智能体节点。"""
    return any(
        isinstance(node, SkillNode)
        or (isinstance(node, AgentNode) and bool(node.config.skill_binding_ids))
        for node in graph.nodes
    )


async def release_sessions(run_id: uuid.UUID, graph: Graph, toolhub: ToolhubService) -> None:
    if not uses_skills(graph):
        return
    try:
        await toolhub.release_skill_sessions(str(run_id))
    except Exception:
        logger.warning("没能放开技能的工作区，等它到期：run=%s", run_id, exc_info=True)


async def release_ended(run_id: uuid.UUID, deps: EngineDeps) -> None:
    """手头没有快照时从库里读：暂停中直接取消的，进程退出的，恢复时准备不了的。

    没开始过的运行没有工作区。还没结束的不能放开：进程退出时，运行可能刚存好暂停的现场。
    """
    try:
        async with deps.session_factory() as session:
            row = await session.get(RunTable, run_id)
            if row is None or row.started_at is None:
                return
            if RunStatus(row.status) not in TERMINAL_RUN_STATUSES:
                return
            snapshot = await run_snapshot(session, row)
    except Exception:
        logger.warning("读不到运行的快照，不放开技能的工作区：run=%s", run_id, exc_info=True)
        return
    if snapshot is not None:
        await release_sessions(run_id, snapshot.graph, deps.toolhub)
