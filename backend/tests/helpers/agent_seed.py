"""直接插表建智能体、版本和运行（docs/design/agent-v1.md 第 21 节）。

只用于准备测试数据：不经服务层，不做校验、不写审计。各组的测试共用，缺什么写进报告由主控加，
不要各自改这里。所有函数只 flush 不 commit，事务由调用方的会话管。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.dsl import (
    DSL_VERSION,
    Graph,
    Snapshot,
    SnapshotLimits,
    SnapshotResources,
    default_graph,
    graph_hash,
)
from app.agent.enums import AgentKind, AgentStatus
from app.agent.tables import AgentTable, AgentVersionTable
from app.runtime.enums import DebugMode, RunStatus
from app.runtime.tables import RunTable

# 测试里的平台默认上限；和配置的默认值无关，断言时用这里的常量
TEST_LIMITS = SnapshotLimits(max_node_executions=100, timeout_seconds=300, max_run_tokens=200_000)


def make_snapshot(
    graph: Graph,
    *,
    published_by: str,
    resources: SnapshotResources | None = None,
    limits: SnapshotLimits = TEST_LIMITS,
) -> Snapshot:
    """按图拼一个快照；resources 不传时为空清单（运行时复查直接通过）。"""
    return Snapshot(
        dsl_version=DSL_VERSION,
        kind=graph.kind,
        graph=graph,
        limits=limits,
        resources=resources or SnapshotResources(),
        published_by=published_by,
    )


async def seed_agent(
    session: AsyncSession,
    *,
    owner_id: str,
    kind: AgentKind = AgentKind.CHAT,
    name: str = "测试智能体",
    graph: Graph | None = None,
    status: AgentStatus = AgentStatus.ACTIVE,
) -> AgentTable:
    """草稿默认是这种类型的默认草稿（第 2.9 节），revision 为 1。"""
    draft = graph if graph is not None else default_graph(kind)
    row = AgentTable(
        name=name,
        description="",
        kind=kind.value,
        owner_id=owner_id,
        status=status.value,
        draft=draft.model_dump(mode="json"),
        draft_revision=1,
        draft_hash=graph_hash(draft),
        draft_updated_by=owner_id,
        draft_updated_at=datetime.now(tz=UTC),
    )
    session.add(row)
    await session.flush()
    return row


async def seed_version(
    session: AsyncSession,
    agent: AgentTable,
    *,
    version: int = 1,
    snapshot: Snapshot | None = None,
    published_by: str | None = None,
    note: str = "",
    make_current: bool = True,
) -> AgentVersionTable:
    """snapshot 不传时用智能体当前的草稿拼一个；make_current 为真时切换当前版本。"""
    publisher = published_by or agent.owner_id
    if snapshot is None:
        snapshot = make_snapshot(Graph.model_validate(agent.draft), published_by=publisher)
    row = AgentVersionTable(
        agent_id=agent.id,
        version=version,
        snapshot=snapshot.model_dump(mode="json"),
        graph_hash=graph_hash(snapshot.graph),
        note=note,
        published_by=publisher,
        published_at=datetime.now(tz=UTC),
    )
    session.add(row)
    await session.flush()
    if make_current:
        agent.current_version_id = row.id
        await session.flush()
    return row


async def seed_run(
    session: AsyncSession,
    agent: AgentTable,
    *,
    created_by: str,
    status: RunStatus = RunStatus.QUEUED,
    version: AgentVersionTable | None = None,
    debug_session_id: uuid.UUID | None = None,
    inputs: dict[str, Any] | None = None,
    state: dict[str, Any] | None = None,
    heartbeat_at: datetime | None = None,
) -> RunTable:
    """version 不传时是调试运行（state 里放草稿编译的快照）；传了是这个版本的正式运行。

    running 的运行必须有心跳（表上的约束），heartbeat_at 不传时取现在。
    """
    debug = version is None
    if state is None and debug:
        graph = Graph.model_validate(agent.draft)
        state = {"snapshot": make_snapshot(graph, published_by=created_by).model_dump(mode="json")}
    if status == RunStatus.RUNNING and heartbeat_at is None:
        heartbeat_at = datetime.now(tz=UTC)
    row = RunTable(
        agent_id=agent.id,
        agent_version_id=None if version is None else version.id,
        kind=agent.kind,
        debug=debug,
        debug_session_id=(debug_session_id or uuid.uuid4()) if debug else None,
        debug_mode=DebugMode.FULL.value if debug else None,
        created_by=created_by,
        status=status.value,
        inputs=inputs or {},
        state=state or {},
        usage={},
        heartbeat_at=heartbeat_at,
        started_at=heartbeat_at,
    )
    session.add(row)
    await session.flush()
    return row
