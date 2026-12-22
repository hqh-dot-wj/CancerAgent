"""从这里往下跑的基准运行（docs/design/agent-v1.md 第 17 节）：能不能沿用，以及接着跑的起点。

- 基准运行：同一个智能体、同一个人的调试运行，已结束（成功、失败、已停止），存下了变量池和
  图上的进度（state.pool、state.graph）；单节点试跑没有整张图的结果和开始节点的输入，不能当基准；
- S 是选中的节点和它在当前草稿里的全部下游，R 是草稿里其余的节点。R 的每个节点在基准运行的快照里
  也有，类型、输出声明都一样；在基准运行里有结论（完成或跳过），完成的选中的出口在草稿里还有；
- 起点：R 的结论；变量池沿用基准运行的，去掉 sys（开始时重算）、S 的输出、草稿里已经删掉的节点；
  会话变量沿用基准运行结束时的值；对话历史截到基准运行那一轮之前。

任一条不满足 400 BASE_RUN_INCOMPATIBLE，detail 写是哪一条。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.dsl import NODE_SPECS, NS_CONV, AnyNode, Graph, Snapshot, node_handles
from app.agent.dsl.scope import graph_links, nodes_by_id, reachable
from app.agent.enums import AgentKind
from app.core.utils import uuid7
from app.runtime import repo
from app.runtime.engine.progress import (
    GRAPH_STATE_KEY,
    RESUME_STATE_KEY,
    GraphProgress,
    PoolState,
    Resume,
    ResumePoint,
    is_pool_state,
)
from app.runtime.engine.runs import POOL_STATE_KEY, SNAPSHOT_STATE_KEY
from app.runtime.enums import DebugMode, RunStatus
from app.runtime.errors import base_run_incompatible
from app.runtime.snapshots import parse_debug_snapshot
from app.runtime.tables import RunTable

__all__ = ["BaseResume", "resume_from_base"]

# 能当基准的运行：结束时存了变量池（中断的没有）
_ENDED = frozenset({RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.CANCELLED})
NOT_FOUND_DETAIL = "基准运行不存在，或不是你在这个智能体上的调试运行"


@dataclass(frozen=True, slots=True)
class BaseResume:
    base_run_id: uuid.UUID
    debug_session_id: uuid.UUID
    inputs: dict[str, Any]
    point: ResumePoint


@dataclass(frozen=True, slots=True)
class _Stored:
    """基准运行存下的：快照、变量池、图上的进度。"""

    snapshot: Snapshot
    pool: PoolState
    progress: GraphProgress


async def resume_from_base(
    session: AsyncSession,
    snapshot: Snapshot,
    *,
    node_id: str,
    base_run_id: str | None,
    user_id: str,
    agent_id: uuid.UUID,
) -> BaseResume:
    """node_id 已确认在草稿（snapshot.graph）里。"""
    base = await _base_run(session, base_run_id, user_id=user_id, agent_id=agent_id)
    stored = _stored(base)
    rest = _rest_nodes(snapshot.graph, node_id)
    _check_rest(rest, stored, snapshot.kind)
    rest_ids = frozenset(node.id for node in rest)
    point = ResumePoint(
        pool=_kept_pool(stored.pool, rest_ids),
        resume=Resume(stored.progress.only(rest_ids), (node_id,)),
        history_before=_history_before(base),
    )
    session_id = base.debug_session_id or uuid7()
    return BaseResume(base.id, session_id, dict(base.inputs or {}), point)


async def _base_run(
    session: AsyncSession, raw_id: str | None, *, user_id: str, agent_id: uuid.UUID
) -> RunTable:
    """别人的、别的智能体的、正式运行，和不存在的一样报：不暴露别人的运行 id 存不存在。"""
    parsed = repo.parse_uuid(raw_id)
    row = None if parsed is None else await repo.get_run(session, parsed)
    if row is None or not row.debug or row.agent_id != agent_id or row.created_by != user_id:
        raise base_run_incompatible(NOT_FOUND_DETAIL)
    status = RunStatus(row.status)
    if status == RunStatus.INTERRUPTED:
        raise base_run_incompatible("基准运行被中断，没有存下变量池")
    if status not in _ENDED:
        raise base_run_incompatible("基准运行还没有结束")
    return row


def _stored(base: RunTable) -> _Stored:
    if base.debug_mode == DebugMode.SINGLE_NODE.value:
        raise base_run_incompatible("基准运行是单节点试跑，没有整张图的结果")
    state = base.state or {}
    pool = state.get(POOL_STATE_KEY)
    if not is_pool_state(pool):
        raise base_run_incompatible("基准运行没有存下变量池")
    progress = GraphProgress.from_state(state.get(GRAPH_STATE_KEY))
    if progress is None:
        raise base_run_incompatible("基准运行没有记下各节点的结果，先完整运行一次")
    snapshot = parse_debug_snapshot(state.get(SNAPSHOT_STATE_KEY))
    if snapshot is None:
        raise base_run_incompatible("基准运行的快照不能解析")
    return _Stored(snapshot, pool, progress)


def _rest_nodes(graph: Graph, node_id: str) -> list[AnyNode]:
    """R：草稿主图里不在选中节点下游的节点，按图里的顺序。"""
    downstream = reachable([node_id], graph_links(graph).successors)
    return [
        node
        for node in nodes_by_id(graph).values()
        if node.parent_id is None and node.id not in downstream
    ]


def _outputs(node: AnyNode, kind: AgentKind) -> tuple[Any, ...]:
    return NODE_SPECS[node.type].outputs(node.config, kind)


def _rest_problem(
    node: AnyNode, base: AnyNode | None, progress: GraphProgress, kind: AgentKind
) -> str | None:
    if base is None or base.type != node.type:
        return f"节点 {node.id} 是基准运行之后新加或换了类型的"
    if _outputs(node, kind) != _outputs(base, kind):
        return f"节点 {node.id} 的输出在基准运行之后改过"
    if node.id in progress.skipped:
        return None
    handles = progress.done.get(node.id)
    if handles is None:
        return f"节点 {node.id} 在基准运行里没有结果"
    gone = sorted(set(handles) - set(node_handles(node)))
    if gone:
        return f"节点 {node.id} 在基准运行里走的出口 {'、'.join(gone)} 已经不在了"
    return None


def _check_rest(rest: Sequence[AnyNode], stored: _Stored, kind: AgentKind) -> None:
    base_nodes = nodes_by_id(stored.snapshot.graph)
    for node in rest:
        problem = _rest_problem(node, base_nodes.get(node.id), stored.progress, kind)
        if problem is not None:
            raise base_run_incompatible(problem)


def _kept_pool(pool: PoolState, rest_ids: frozenset[str]) -> dict[str, dict[str, Any]]:
    """R 的输出（开始节点的命名空间就是它的 id）和会话变量；sys 开始时重算，不带。"""
    keep = rest_ids | {NS_CONV}
    return {namespace: dict(values) for namespace, values in pool.items() if namespace in keep}


def _history_before(base: RunTable) -> datetime:
    """基准运行那一轮的建立时间；基准本身也是从这里往下跑的，沿用它的截止时间。"""
    if base.debug_mode == DebugMode.FROM_NODE.value:
        point = ResumePoint.from_state((base.state or {}).get(RESUME_STATE_KEY))
        if point is not None and point.history_before is not None:
            return point.history_before
    return base.created_at
