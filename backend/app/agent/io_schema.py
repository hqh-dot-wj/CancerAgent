"""智能体的输入输出（docs/design/agent-v1.md 第 28.4 节）。

子流程节点、智能体工具按目标的输入输出生成配置和函数：

- inputs：任务型是开始节点的 inputs（名字为空的不算），对话型是一个必填的 query（string）；
- outputs：任务型是结束节点的输出，类型按 dsl.scope.resolved_outputs 推导；对话型是 text。

io-schema 接口取当前版本，runtime 经 app.agent.service 按版本 id 批量取。版本里的图先经
dsl/migrate.py 升级（同 service.load_published_snapshot）。已删除的智能体按不存在处理：
它的版本不出现在 describe_versions 的结果里。
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent import repo
from app.agent.dsl import (
    SUBFLOW_QUERY_INPUT,
    SUBFLOW_TEXT_OUTPUT,
    EndNode,
    FieldDecl,
    OutputDecl,
    Snapshot,
    StartNode,
    VarType,
)
from app.agent.dsl.scope import resolved_outputs
from app.agent.dsl.snapshot import load_snapshot
from app.agent.enums import AgentKind
from app.agent.errors import agent_not_found, agent_not_published
from app.agent.repo import AgentHead
from app.agent.schemas import AgentIoOut, AgentIoOutput
from app.agent.tables import AgentVersionTable

if TYPE_CHECKING:
    # 只用作注解：validation 也用这里的推导，运行时不导入接口层，免得校验包依赖请求上下文
    from app.agent.agents_service import AgentContext
    from app.iam.resource_deps import AuthorizedResource

__all__ = [
    "CHAT_INPUTS",
    "CHAT_OUTPUTS",
    "AgentIo",
    "describe_current_io",
    "describe_versions",
    "get_io_schema",
    "typed_outputs",
    "version_io",
]

# 对话型目标只有一个输入、一个输出（第 28.1 节）
CHAT_INPUTS: tuple[FieldDecl, ...] = (
    FieldDecl(name=SUBFLOW_QUERY_INPUT, type=VarType.STRING, required=True),
)
CHAT_OUTPUTS: tuple[OutputDecl, ...] = (OutputDecl(SUBFLOW_TEXT_OUTPUT, VarType.STRING),)


@dataclass(frozen=True, slots=True)
class AgentIo:
    agent_id: str
    version_id: str
    name: str
    description: str
    kind: AgentKind
    inputs: tuple[FieldDecl, ...]
    outputs: tuple[OutputDecl, ...]


def _task_io(snapshot: Snapshot) -> tuple[tuple[FieldDecl, ...], tuple[OutputDecl, ...]]:
    """发布过的任务型恰好有一个开始、一个结束节点；万一没有就是空的。"""
    graph = snapshot.graph
    start = next((node for node in graph.nodes if isinstance(node, StartNode)), None)
    end = next((node for node in graph.nodes if isinstance(node, EndNode)), None)
    inputs = () if start is None else tuple(item for item in start.config.inputs if item.name)
    outputs = () if end is None else resolved_outputs(graph, snapshot.kind, end.id)
    return inputs, outputs


def version_io(head: AgentHead, version_id: str, snapshot: Snapshot) -> AgentIo:
    """一个版本的输入输出；名称、说明取智能体现在的（版本里不存）。"""
    if snapshot.kind == AgentKind.CHAT:
        inputs, outputs = CHAT_INPUTS, CHAT_OUTPUTS
    else:
        inputs, outputs = _task_io(snapshot)
    return AgentIo(
        agent_id=str(head.id),
        version_id=version_id,
        name=head.name,
        description=head.description,
        kind=snapshot.kind,
        inputs=inputs,
        outputs=outputs,
    )


def typed_outputs(io: AgentIo) -> list[tuple[str, VarType]]:
    """类型推得出来的输出（名字、类型、顺序）。推不出来的发布校验已经拦住，这里只是兜底，
    io-schema 和 SUBFLOW_OUTPUTS_CHANGED 的比对都只认这些。
    """
    return [(item.name, item.type) for item in io.outputs if item.type is not None]


def _stored_io(head: AgentHead, version: AgentVersionTable) -> AgentIo:
    return version_io(head, str(version.id), load_snapshot(version.snapshot))


def _parsed(raw_ids: Collection[str]) -> dict[str, uuid.UUID]:
    """原文 → UUID；不是合法 UUID 的按找不到处理。"""
    found: dict[str, uuid.UUID] = {}
    for raw in raw_ids:
        parsed = repo.parse_uuid(raw)
        if parsed is not None:
            found[raw] = parsed
    return found


async def describe_versions(
    session: AsyncSession, version_ids: Sequence[str]
) -> dict[str, AgentIo]:
    """按版本 id 批量取，一次查询；键是传进来的原文。

    找不到的版本、已删除的智能体的版本不在结果里。
    """
    wanted = _parsed(version_ids)
    rows = await repo.get_versions_of_active_agents(session, set(wanted.values()))
    described = {key: _stored_io(head, version) for key, (version, head) in rows.items()}
    return {raw: described[key] for raw, key in wanted.items() if key in described}


async def describe_current_io(session: AsyncSession, agent_id: str) -> AgentIo | None:
    """智能体当前版本的输入输出；智能体不存在、已删除或没有当前版本时为 None。"""
    parsed = repo.parse_uuid(agent_id)
    if parsed is None:
        return None
    found = (await repo.get_agents_with_current(session, [parsed])).get(parsed)
    if found is None:
        return None
    head, version = found
    return None if version is None else _stored_io(head, version)


async def get_io_schema(ctx: AgentContext, agent: AuthorizedResource) -> AgentIoOut:
    """GET /agents/{id}/io-schema；没有当前版本 409 AGENT_NOT_PUBLISHED。

    守卫（use）已经找到了智能体；守卫之后才被删除的（并发）报 404 AGENT_NOT_FOUND。
    """
    agent_id = uuid.UUID(agent.ref.resource_id)
    found = (await repo.get_agents_with_current(ctx.session, [agent_id])).get(agent_id)
    if found is None:
        raise agent_not_found()
    head, version = found
    if version is None:
        raise agent_not_published()
    io = _stored_io(head, version)
    return AgentIoOut(
        agent_id=io.agent_id,
        version_id=io.version_id,
        name=io.name,
        description=io.description,
        kind=io.kind,
        inputs=list(io.inputs),
        outputs=[AgentIoOutput(name=name, type=var_type) for name, var_type in typed_outputs(io)],
    )
