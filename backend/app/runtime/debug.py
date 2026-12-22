"""调试运行（docs/design/agent-v1.md 第 17 节）：用草稿编译临时快照，建一条 debug=true 的运行。

顺序：调试方式要的参数 → 本人并发上限 → 编译临时快照（412、400 GRAPH_INVALID 由 agent 抛出）
→ 按调试方式校验 → 落库。启动由调用方在提交之后做（ApiRuntime.launch）：运行还没提交，引擎读不到它。

- full：inputs 按开始节点的声明校验；
- single_node：node_id 在草稿里、不是开始节点，node_inputs 按节点用到的变量校验，存进
  state.node_inputs；inputs 不用。试的是容器时连同内部一起试，用到的变量含内部节点用到的；
- from_node：node_id 在草稿里，基准运行能沿用（debug_base.py），起点存进 state.resume；
  归入基准运行的调试会话，inputs 抄基准运行的；
- 两种方式的 node_id 都只能是主图上的节点：容器内的节点按草稿里没有它处理（第 28.5 节）。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent import service as agent_service
from app.agent.dsl import START_NODE_ID, Snapshot
from app.agent.dsl.scope import nodes_by_id
from app.agent.enums import AgentKind
from app.core.config import Settings
from app.core.utils import uuid7
from app.runtime import repo
from app.runtime.debug_base import resume_from_base
from app.runtime.engine.progress import RESUME_STATE_KEY
from app.runtime.engine.runs import NODE_INPUTS_STATE_KEY, SNAPSHOT_STATE_KEY
from app.runtime.enums import DebugMode, RunStatus
from app.runtime.errors import base_run_incompatible, debug_node_invalid, debug_run_limit
from app.runtime.inputs import validate_node_inputs, validate_start_inputs
from app.runtime.schemas import DebugRunCreateIn
from app.runtime.tables import RunTable

__all__ = ["SNAPSHOT_STATE_KEY", "DebugRunCreated", "create_debug_run"]


@dataclass(frozen=True, slots=True)
class DebugRunCreated:
    run_id: uuid.UUID
    debug_session_id: uuid.UUID
    kind: AgentKind


@dataclass(frozen=True, slots=True)
class _ModeSetup:
    """按调试方式算出来的运行字段。state 是接口层要写的键（临时快照之外）。"""

    session_id: uuid.UUID
    inputs: dict[str, Any]
    state: dict[str, Any] = field(default_factory=dict)
    node_id: str | None = None
    base_run_id: uuid.UUID | None = None


async def _session_id(
    session: AsyncSession, raw: str | None, *, user_id: str, agent_id: uuid.UUID
) -> uuid.UUID:
    """沿用传入的调试会话；不是合法 UUID、或里面有别人的运行时另起一个，返回值告诉前端实际用的。

    调试会话的多轮历史取同一会话里之前的运行，不能借别人的会话 id 读到别人的对话。
    """
    given = repo.parse_uuid(raw)
    if given is None:
        return uuid7()
    foreign = await repo.has_foreign_session_runs(
        session, given, user_id=user_id, agent_id=agent_id
    )
    return uuid7() if foreign else given


def _required_fields(data: DebugRunCreateIn) -> None:
    """不用读库就能判断的：单节点、从这里往下跑都要 node_id，从这里往下跑还要 base_run_id。"""
    if data.mode == DebugMode.FULL:
        return
    if not data.node_id:
        raise debug_node_invalid("缺少 node_id")
    if data.mode == DebugMode.FROM_NODE and not data.base_run_id:
        raise base_run_incompatible("缺少 base_run_id")


def _draft_node(snapshot: Snapshot, node_id: str, mode: DebugMode) -> str:
    """调试的节点：要在主图上。容器内的节点只能连同容器一起试，按草稿里没有它处理（第 28.5 节）。"""
    node = nodes_by_id(snapshot.graph).get(node_id)
    if node is None or node.parent_id is not None:
        raise debug_node_invalid(f"草稿里没有节点 {node_id}")
    if mode == DebugMode.SINGLE_NODE and node_id == START_NODE_ID:
        raise debug_node_invalid("开始节点不能单独试跑")
    return node_id


async def _mode_setup(
    session: AsyncSession,
    snapshot: Snapshot,
    data: DebugRunCreateIn,
    *,
    user_id: str,
    agent_id: uuid.UUID,
) -> _ModeSetup:
    if data.mode == DebugMode.FROM_NODE:
        node_id = _draft_node(snapshot, str(data.node_id), data.mode)
        based = await resume_from_base(
            session,
            snapshot,
            node_id=node_id,
            base_run_id=data.base_run_id,
            user_id=user_id,
            agent_id=agent_id,
        )
        state = {RESUME_STATE_KEY: based.point.to_state()}
        return _ModeSetup(based.debug_session_id, based.inputs, state, node_id, based.base_run_id)
    if data.mode == DebugMode.SINGLE_NODE:
        node_id = _draft_node(snapshot, str(data.node_id), data.mode)
        values = validate_node_inputs(snapshot, node_id, data.node_inputs)
        session_id = await _session_id(
            session, data.debug_session_id, user_id=user_id, agent_id=agent_id
        )
        return _ModeSetup(session_id, {}, {NODE_INPUTS_STATE_KEY: values}, node_id)
    inputs = validate_start_inputs(snapshot, data.inputs)
    session_id = await _session_id(
        session, data.debug_session_id, user_id=user_id, agent_id=agent_id
    )
    return _ModeSetup(session_id, inputs)


async def create_debug_run(
    session: AsyncSession,
    scope: agent_service.AccessScope,
    settings: Settings,
    *,
    agent_id: str,
    data: DebugRunCreateIn,
) -> DebugRunCreated:
    """只 flush，不提交。并发上限的计数和插入在同一个事务里，靠本人的咨询锁串行。"""
    _required_fields(data)
    user_id = scope.principal.user_id
    await repo.lock_debug_quota(session, user_id)
    limit = settings.runtime_debug_concurrency_per_user
    if await repo.count_active_debug_runs(session, user_id) >= limit:
        raise debug_run_limit(limit)
    compiled = await agent_service.compile_debug_snapshot(
        session, scope, agent_id=agent_id, draft_revision=data.draft_revision
    )
    snapshot = compiled.snapshot
    agent_uuid = uuid.UUID(compiled.agent_id)
    setup = await _mode_setup(session, snapshot, data, user_id=user_id, agent_id=agent_uuid)
    row = await repo.add_run(
        session,
        RunTable(
            agent_id=agent_uuid,
            kind=snapshot.kind.value,
            debug=True,
            debug_session_id=setup.session_id,
            created_by=user_id,
            status=RunStatus.QUEUED.value,
            inputs=setup.inputs,
            state={SNAPSHOT_STATE_KEY: snapshot.model_dump(mode="json"), **setup.state},
            debug_mode=data.mode.value,
            debug_node_id=setup.node_id,
            base_run_id=setup.base_run_id,
        ),
    )
    return DebugRunCreated(row.id, setup.session_id, AgentKind(snapshot.kind))
