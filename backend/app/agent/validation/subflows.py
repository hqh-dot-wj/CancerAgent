"""子流程、智能体工具的资源校验（docs/design/agent-v1.md 第 13.3、13.4、28.4 节）。

子流程节点和每个智能体工具都是一个调用点（call_sites.py），按顺序查，前一项不过就不往下查：

1. 目标就是自己：CALL_CYCLE；
2. 目标不存在、已删除：SUBFLOW_NOT_FOUND；
3. 查使用权时（with_permissions）：看不到 SUBFLOW_NOT_FOUND，没有 use SUBFLOW_NOT_USABLE；
   按谁的权限查的人已经不在了（principal 为 None），存在的都报 SUBFLOW_NOT_USABLE；
4. 没有当前版本：SUBFLOW_NOT_PUBLISHED。回滚按快照里锁定的版本查，找不到报 SUBFLOW_NOT_FOUND。

查使用权时（发布、调试运行、按发布标准检查草稿），过了这几项的调用点再查下面几项，有几个报几个：
目标能暂停（SUBFLOW_PAUSE_UNSUPPORTED，pausing.py），调用链（CALL_CYCLE、CALL_DEPTH_EXCEEDED，
call_chain.py），子流程节点的输入输出（subflow_io.py）。问题落在调用点上，参数 agent_id 是配置里的
原文；智能体工具的取值也在这一步报。

保存草稿时只查第 1、2、4 项（第 4 节）：目标的输入输出、能否暂停、调用链都是目标的内容，
先过了可见和 use 才查，免得编辑者凭一个看不到的 id 探出目标的输入名。智能体工具的取值不涉及
目标，保存草稿时照样报。

查库：目标和当前版本一次（同一个检查器里只查一次，编快照的 subflows 用同一份），使用权一次，
调用链每层一次（保存草稿时不查）；图里没有调用点时一次都不查。

运行时复查（check_snapshot）按快照的 resources.agents 和 subflows 查：智能体不存在、已删除、
发布人失去 use，或锁定的版本找不到。版本锁定了不会变，不再查输入输出和调用链。
智能体的问题不带节点位置，版本的带调用点所在的节点。
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from app.agent.dsl import Graph, Snapshot
from app.agent.enums import AgentKind
from app.agent.validation.agent_targets import (
    AgentLookup,
    CallTarget,
    TargetAgent,
    canonical_id,
)
from app.agent.validation.call_chain import CALL_DEPTH_MAX, ChainStart, chain_codes
from app.agent.validation.call_sites import CallSite, agent_tool_issues, graph_call_sites
from app.agent.validation.pausing import snapshot_pauses
from app.agent.validation.report import Issue, IssueCode, IssueParam, make_issue
from app.agent.validation.subflow_io import subflow_io_issues
from app.iam.ports import GrantStore
from app.iam.principal import Principal
from app.iam.resource_deps import batch_allowed_actions
from app.iam.resources import ResourceRef

__all__ = ["SubflowCheck"]

USE_ACTION = "use"
# 调用点的 key 里，智能体工具是「节点 id/目标 id」：斜杠前是节点
SITE_SEPARATOR = "/"

# 发布人对目标的权限：能用、看得到但不能用、看不到
type Access = Literal["usable", "visible", "hidden"]
# 一个调用点查到的目标版本，或者在前几项就没过的问题码
type Outcome = tuple[CallSite, CallTarget | IssueCode]


@dataclass(frozen=True, slots=True)
class _Targets:
    """一次校验里各调用点的目标。access 为 None：不查使用权；locked 为 None：用当前版本。"""

    agents: Mapping[str, TargetAgent]
    access: Mapping[str, Access] | None
    locked: Mapping[str, CallTarget] | None


def _site_issue(site: CallSite, code: IssueCode, **extra: IssueParam) -> Issue:
    params: dict[str, IssueParam] = {"agent_id": site.agent_id, **extra}
    return make_issue(code, node_id=site.node_id, path=site.path, params=params)


def _access_of(actions: Collection[str]) -> Access:
    if USE_ACTION in actions:
        return "usable"
    return "visible" if actions else "hidden"


def _denied(access: Mapping[str, Access] | None, agent_id: str) -> IssueCode | None:
    if access is None:
        return None
    state = access.get(agent_id, "hidden")
    if state == "usable":
        return None
    return IssueCode.SUBFLOW_NOT_USABLE if state == "visible" else IssueCode.SUBFLOW_NOT_FOUND


def _version(
    site: CallSite, agent: TargetAgent, locked: Mapping[str, CallTarget] | None
) -> CallTarget | IssueCode:
    if locked is None:
        return IssueCode.SUBFLOW_NOT_PUBLISHED if agent.current is None else agent.current
    version = locked.get(site.key)
    if version is None or version.io.agent_id != agent.ref.resource_id:
        return IssueCode.SUBFLOW_NOT_FOUND
    return version


def _resolve(site: CallSite, targets: _Targets, root: str | None) -> CallTarget | IssueCode:
    target_id = site.target
    if target_id == root:
        return IssueCode.CALL_CYCLE
    agent = targets.agents.get(target_id)
    if agent is None:
        return IssueCode.SUBFLOW_NOT_FOUND
    denied = _denied(targets.access, target_id)
    return denied if denied is not None else _version(site, agent, targets.locked)


def _chain_issue(site: CallSite, code: IssueCode) -> Issue:
    if code == IssueCode.CALL_DEPTH_EXCEEDED:
        return _site_issue(site, code, max=CALL_DEPTH_MAX)
    return _site_issue(site, code)


def _target_issues(
    graph: Graph, kind: AgentKind, site: CallSite, *, target: CallTarget, chain: IssueCode | None
) -> list[Issue]:
    issues: list[Issue] = []
    if snapshot_pauses(target.snapshot):
        issues.append(_site_issue(site, IssueCode.SUBFLOW_PAUSE_UNSUPPORTED))
    if chain is not None:
        issues.append(_chain_issue(site, chain))
    if site.subflow is not None:
        config = site.subflow
        issues.extend(
            subflow_io_issues(graph, kind, node_id=site.node_id, config=config, io=target.io)
        )
    return issues


# ---------------------------------------------------------------- 运行时复查


def _agent_recheck(
    agent_id: str, refs: Mapping[str, ResourceRef], access: Mapping[str, Access]
) -> Issue | None:
    key = canonical_id(agent_id)
    code = IssueCode.SUBFLOW_NOT_FOUND if key not in refs else _denied(access, key)
    return None if code is None else make_issue(code, params={"agent_id": agent_id})


def _version_rechecks(subflows: Mapping[str, str], found: Collection[str]) -> list[Issue]:
    return [
        make_issue(
            IssueCode.SUBFLOW_NOT_FOUND,
            node_id=site.partition(SITE_SEPARATOR)[0],
            params={"version_id": version_id},
        )
        for site, version_id in subflows.items()
        if canonical_id(version_id) not in found
    ]


# ---------------------------------------------------------------- 检查器


class SubflowCheck:
    """一次发布、调试、保存草稿或复查里的子流程检查。agent_id 是被校验的智能体（判环的起点）。"""

    def __init__(
        self,
        lookup: AgentLookup,
        *,
        principal: Principal | None,
        grants: GrantStore,
        agent_id: str | None,
    ) -> None:
        self._lookup = lookup
        self._principal = principal
        self._grants = grants
        self._root = None if agent_id is None else canonical_id(agent_id)
        self._found: dict[str, TargetAgent] = {}
        self._asked: set[str] = set()

    async def check(
        self,
        graph: Graph,
        kind: AgentKind,
        *,
        with_permissions: bool,
        pinned: Mapping[str, str] | None = None,
    ) -> list[Issue]:
        """pinned 是快照的 subflows（回滚）：按锁定的版本查；不传时按目标现在的当前版本。"""
        issues = agent_tool_issues(graph)
        sites = graph_call_sites(graph)
        if not sites:
            return issues
        targets = await self._gather(sites, with_permissions=with_permissions, pinned=pinned)
        outcomes = [(site, _resolve(site, targets, self._root)) for site in sites]
        if not with_permissions:
            # 保存草稿：只报自己、不存在、没发布，目标的内容不往下查
            missing = [
                _site_issue(site, code) for site, code in outcomes if isinstance(code, IssueCode)
            ]
            return [*issues, *missing]
        return [*issues, *await self._reached(graph, kind, outcomes)]

    async def snapshot_subflows(self, graph: Graph) -> dict[str, str]:
        """快照的 subflows（第 12.3 节）：调用点 → 目标的当前版本 id。

        发布、调试都先校验再编快照，用的是校验时取过的那一份，两步之间目标再发布也不影响。
        """
        sites = graph_call_sites(graph)
        agents = await self._targets(sites)
        subflows: dict[str, str] = {}
        for site in sites:
            agent = agents.get(site.target)
            if agent is not None and agent.current is not None:
                subflows[site.key] = agent.current.io.version_id
        return subflows

    async def check_snapshot(self, snapshot: Snapshot) -> list[Issue]:
        """运行时复查：resources.agents 里的智能体还在、发布人还能用，subflows 里的版本还在。"""
        agent_ids = list(dict.fromkeys(snapshot.resources.agents))
        subflows = snapshot.subflows
        if not agent_ids and not subflows:
            return []
        refs = await self._lookup.refs([canonical_id(agent_id) for agent_id in agent_ids])
        access = await self._access(refs)
        versions = list(dict.fromkeys(canonical_id(item) for item in subflows.values()))
        found = await self._lookup.version_agents(versions) if versions else {}
        issues = [_agent_recheck(agent_id, refs, access) for agent_id in agent_ids]
        checked = [issue for issue in issues if issue is not None]
        return [*checked, *_version_rechecks(subflows, found)]

    async def _reached(
        self, graph: Graph, kind: AgentKind, outcomes: Sequence[Outcome]
    ) -> list[Issue]:
        """查过可见和 use 以后：没过前几项的报问题码，过了的再查暂停、调用链和输入输出。"""
        starts = [
            ChainStart(site.key, outcome.io.agent_id, outcome.snapshot)
            for site, outcome in outcomes
            if not isinstance(outcome, IssueCode)
        ]
        chain = await chain_codes(starts, root=self._root, lookup=self._lookup)
        issues: list[Issue] = []
        for site, outcome in outcomes:
            if isinstance(outcome, IssueCode):
                issues.append(_site_issue(site, outcome))
                continue
            found = chain.get(site.key)
            issues.extend(_target_issues(graph, kind, site, target=outcome, chain=found))
        return issues

    async def _gather(
        self,
        sites: Sequence[CallSite],
        *,
        with_permissions: bool,
        pinned: Mapping[str, str] | None,
    ) -> _Targets:
        agents = await self._targets(sites)
        refs = {key: agent.ref for key, agent in agents.items()}
        access = await self._access(refs) if with_permissions else None
        locked = None if pinned is None else await self._locked(sites, pinned)
        return _Targets(agents=agents, access=access, locked=locked)

    async def _targets(self, sites: Sequence[CallSite]) -> dict[str, TargetAgent]:
        """目标智能体和当前版本；同一个检查器里每个目标只查一次。目标就是自己的不查。"""
        wanted = list(dict.fromkeys(site.target for site in sites if site.target != self._root))
        missing = [key for key in wanted if key not in self._asked]
        if missing:
            self._found.update(await self._lookup.agents(missing))
            self._asked.update(missing)
        return {key: self._found[key] for key in wanted if key in self._found}

    async def _access(self, refs: Mapping[str, ResourceRef]) -> dict[str, Access]:
        if self._principal is None:
            return dict.fromkeys(refs, "visible")
        actions = await batch_allowed_actions(self._principal, self._grants, refs.values())
        return {key: _access_of(actions.get(ref.resource_id, ())) for key, ref in refs.items()}

    async def _locked(
        self, sites: Sequence[CallSite], pinned: Mapping[str, str]
    ) -> dict[str, CallTarget]:
        wanted = {site.key: canonical_id(pinned[site.key]) for site in sites if site.key in pinned}
        versions = await self._lookup.versions(list(dict.fromkeys(wanted.values())))
        return {key: versions[version] for key, version in wanted.items() if version in versions}
