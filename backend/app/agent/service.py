"""agent 模块对外的门面（docs/design/agent-v1.md 第 10.1 节）：runtime 只经这里读智能体和快照。

接口层（app/agent/api/）不走这里，直接用 drafts.py、versions.py。
子流程、智能体工具（第 28.4、28.5 节）经 describe_versions 按快照 subflows 里锁定的版本 id
取目标的输入输出和类型（实现在 io_schema.py）；调用点的写法见 validation/call_sites.py。
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent import repo
from app.agent.drafts import parse_graph
from app.agent.dsl import Snapshot
from app.agent.enums import AgentKind
from app.agent.errors import (
    agent_not_found,
    agent_not_published,
    agent_version_not_found,
    draft_revision_mismatch,
)
from app.agent.io_schema import AgentIo, describe_current_io, describe_versions
from app.agent.tables import AgentTable
from app.agent.validation.report import Issue
from app.agent.validation.resources import ResourceChecker
from app.agent.validation.tool_resources import ToolhubUnavailableError
from app.agent.validation.tool_uses import snapshot_tool_uses
from app.agent.versions import compile_snapshot, parse_snapshot
from app.core.config import get_settings
from app.iam.ports import GrantStore
from app.iam.principal import Principal
from app.iam.resources import BoundResources
from app.toolhub.service import ToolhubService

__all__ = [
    "AccessScope",
    "AgentBrief",
    "AgentIo",
    "CompiledSnapshot",
    "ToolhubUnavailableError",
    "check_snapshot_resources",
    "compile_debug_snapshot",
    "describe_current_io",
    "describe_versions",
    "get_agent_brief",
    "load_published_snapshot",
    "snapshot_uses_toolhub",
]


@dataclass(frozen=True, slots=True)
class AccessScope:
    """按谁的权限查资源：发布时是发布人，调试时是调试人，运行时复查是这个版本的发布人。

    grants、resources 要和调用方用同一个数据库会话。toolhub、agent_id 在图里用到工具或
    HTTP 请求时才需要（M2.3）：api 取 app.state 上的那一份，运行时复查取 EngineDeps.toolhub；
    agent_id 是被查的智能体，绑定和凭据都属于它。编译调试快照时 agent_id 取参数里的。
    """

    principal: Principal
    grants: GrantStore
    resources: BoundResources
    toolhub: ToolhubService | None = None
    agent_id: str | None = None


@dataclass(frozen=True, slots=True)
class AgentBrief:
    id: str
    name: str
    kind: AgentKind
    owner_id: str
    current_version_id: str | None


@dataclass(frozen=True, slots=True)
class CompiledSnapshot:
    """agent_version_id、version 在调试运行里为 None：临时快照不写 agent_version。"""

    agent_id: str
    agent_version_id: str | None
    version: int | None
    snapshot: Snapshot


def _checker(
    session: AsyncSession, scope: AccessScope, *, agent_id: str | None = None
) -> ResourceChecker:
    return ResourceChecker(
        session,
        principal=scope.principal,
        grants=scope.grants,
        resources=scope.resources,
        toolhub=scope.toolhub,
        agent_id=agent_id or scope.agent_id,
    )


async def _active_agent(session: AsyncSession, agent_id: str) -> AgentTable | None:
    parsed = repo.parse_uuid(agent_id)
    return None if parsed is None else await repo.get_agent(session, parsed)


async def get_agent_brief(session: AsyncSession, agent_id: str) -> AgentBrief | None:
    """不存在、已删除、agent_id 不是合法 UUID，都返回 None。"""
    row = await _active_agent(session, agent_id)
    if row is None:
        return None
    current = row.current_version_id
    return AgentBrief(
        id=str(row.id),
        name=row.name,
        kind=AgentKind(row.kind),
        owner_id=row.owner_id,
        current_version_id=None if current is None else str(current),
    )


async def load_published_snapshot(
    session: AsyncSession, agent_id: str, *, version_id: str | None = None
) -> CompiledSnapshot:
    """version_id 为空时取当前版本，graph 已经过 dsl/migrate.py 升级。

    智能体不存在抛 agent_not_found()，没有当前版本抛 agent_not_published()，
    版本不属于这个智能体抛 agent_version_not_found()。
    """
    row = await _active_agent(session, agent_id)
    if row is None:
        raise agent_not_found()
    if version_id is None and row.current_version_id is None:
        raise agent_not_published()
    wanted = row.current_version_id if version_id is None else repo.parse_uuid(version_id)
    version = None if wanted is None else await repo.get_version(session, row.id, wanted)
    if version is None:
        raise agent_version_not_found()
    return CompiledSnapshot(
        agent_id=str(row.id),
        agent_version_id=str(version.id),
        version=version.version,
        snapshot=parse_snapshot(version.snapshot),
    )


async def compile_debug_snapshot(
    session: AsyncSession, scope: AccessScope, *, agent_id: str, draft_revision: int
) -> CompiledSnapshot:
    """用草稿编译临时快照（第 17 节），和发布用同一个编译函数，只是不写 agent_version。

    按 scope（调试人）的权限跑 validate_for_publish。draft_revision 不是最新的抛 412
    ETAG_MISMATCH；dsl_version 不认识抛 dsl_version_unsupported()；有 error 级问题抛
    graph_invalid(issues)。智能体不存在抛 agent_not_found()。

    平台默认上限取 get_settings()：签名里没有 settings，测试里要换配置就 monkeypatch 它。
    图里用到工具或 HTTP 请求而 scope.toolhub 为空时抛 ToolhubUnavailableError（装配错误）。
    """
    row = await _active_agent(session, agent_id)
    if row is None:
        raise agent_not_found()
    if row.draft_revision != draft_revision:
        raise draft_revision_mismatch()
    snapshot = await compile_snapshot(
        parse_graph(row.draft),
        kind=AgentKind(row.kind),
        settings=get_settings(),
        checker=_checker(session, scope, agent_id=str(row.id)),
        published_by=scope.principal.user_id,
    )
    return CompiledSnapshot(
        agent_id=str(row.id), agent_version_id=None, version=None, snapshot=snapshot
    )


async def check_snapshot_resources(
    session: AsyncSession, scope: AccessScope, snapshot: Snapshot
) -> list[Issue]:
    """运行时复查（第 13.4 节）：按快照再查存在、状态和使用权。

    和发布时的资源检查是同一套批量查询；runtime/access.py 把问题码映射成运行错误码。
    返回空列表表示可以运行。模型、知识库按 resources 的清单查，问题不带节点位置；
    工具绑定、操作和 HTTP 目标按快照的图和 bindings 查，问题带节点位置，要 scope 里的
    toolhub 和 agent_id（snapshot_uses_toolhub 为真时），缺了抛 ToolhubUnavailableError。
    子流程、智能体工具（M2.4）：resources.agents 里的智能体不存在、已删除或发布人没有 use，
    subflows 里锁定的版本找不到，报 SUBFLOW_NOT_FOUND、SUBFLOW_NOT_USABLE（参数 agent_id
    或 version_id）。
    """
    return await _checker(session, scope).recheck(snapshot)


def snapshot_uses_toolhub(snapshot: Snapshot) -> bool:
    """复查这份快照要不要调 toolhub：用到了工具绑定或 HTTP 请求。"""
    return bool(snapshot_tool_uses(snapshot))
