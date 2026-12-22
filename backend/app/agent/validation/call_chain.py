"""调用链：环和深度（docs/design/agent-v1.md 第 3.4、13.3、28.4 节）。

从本图每个调用点的目标版本出发，沿各版本快照里的 subflows（锁定的版本）往下展开，
按智能体 id 判环。深度：自己是 0，每经过一个调用点加 1，超过 CALL_DEPTH_MAX 报
CALL_DEPTH_EXCEEDED；路径上再次出现同一个智能体报 CALL_CYCLE（两个都有时报环）。
问题落在本图的调用点上，一个调用点只报一个。

每层一次批量查询，最多三层：第一层是调用点的目标（资源校验已经取过），第二层按版本 id
取快照，第三层只取版本属于哪个智能体（第三层已经超深，只看是不是环）。
已删除的智能体的版本在第二层不再往下展开：它的调用方运行时复查就会失败，走不到下面。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from app.agent.dsl import Snapshot
from app.agent.validation.agent_targets import AgentLookup, canonical_id
from app.agent.validation.report import IssueCode

__all__ = ["CALL_DEPTH_MAX", "ChainStart", "chain_codes"]

# 子运行最多嵌套两层：A 调 B、B 调 C 可以，C 再调就超了（runtime 的 call_depth 同一个上限）
CALL_DEPTH_MAX = 2

type Codes = dict[str, IssueCode]


@dataclass(frozen=True, slots=True)
class ChainStart:
    """本图的一个调用点和它的目标版本：从这里往下展开。"""

    site: str
    agent_id: str  # 目标智能体 id，规范写法
    snapshot: Snapshot


@dataclass(frozen=True, slots=True)
class _Path:
    site: str
    agents: tuple[str, ...]  # 从自己起经过的智能体 id
    snapshot: Snapshot  # 路径末端的版本


def _callees(path: _Path) -> list[str]:
    """路径末端的版本里锁定的目标版本 id（规范写法），去重。"""
    return list(dict.fromkeys(canonical_id(item) for item in path.snapshot.subflows.values()))


def _called(paths: Sequence[_Path]) -> list[str]:
    return list(dict.fromkeys(version_id for path in paths for version_id in _callees(path)))


def _record(found: Codes, site: str, code: IssueCode) -> None:
    if code == IssueCode.CALL_CYCLE:
        found[site] = code
    else:
        found.setdefault(site, code)


def _extend(
    paths: Sequence[_Path], loaded: Mapping[str, tuple[str, Snapshot]], found: Codes
) -> list[_Path]:
    """往下走一层：loaded 是版本 id → （智能体 id, 快照）。回到路径上的智能体就是环。"""
    longer: dict[tuple[str, tuple[str, ...], str], _Path] = {}
    for path in paths:
        for version_id in _callees(path):
            target = loaded.get(version_id)
            if target is None:
                continue
            agent_id, snapshot = target
            if agent_id in path.agents:
                _record(found, path.site, IssueCode.CALL_CYCLE)
                continue
            agents = (*path.agents, agent_id)
            longer.setdefault((path.site, agents, version_id), _Path(path.site, agents, snapshot))
    return list(longer.values())


async def _descend(paths: Sequence[_Path], lookup: AgentLookup, found: Codes) -> list[_Path]:
    called = _called(paths)
    if not called:
        return []
    versions = await lookup.versions(called)
    loaded = {key: (item.io.agent_id, item.snapshot) for key, item in versions.items()}
    return _extend(paths, loaded, found)


def _overflow(paths: Sequence[_Path], agents_of: Mapping[str, str], found: Codes) -> None:
    """末端已经是最深的一层：它还调别的就超深；调回路径上的智能体按环报。"""
    for path in paths:
        for version_id in _callees(path):
            agent_id = agents_of.get(version_id)
            cycle = agent_id is not None and agent_id in path.agents
            code = IssueCode.CALL_CYCLE if cycle else IssueCode.CALL_DEPTH_EXCEEDED
            _record(found, path.site, code)


async def chain_codes(
    starts: Sequence[ChainStart], *, root: str | None, lookup: AgentLookup
) -> dict[str, IssueCode]:
    """调用点 → CALL_CYCLE 或 CALL_DEPTH_EXCEEDED；没问题的调用点不在结果里。

    root 是被校验的智能体（规范写法），为 None 时不知道是谁，只查目标以下的环和深度。
    目标就是自己的调用点由调用方先报掉，不在 starts 里。
    """
    head = () if root is None else (root,)
    paths = [_Path(start.site, (*head, start.agent_id), start.snapshot) for start in starts]
    found: Codes = {}
    # 深度 1 起每往下一层取一次快照，到 CALL_DEPTH_MAX 为止；再往下只取版本属于谁
    for _depth in range(1, CALL_DEPTH_MAX):
        paths = await _descend(paths, lookup, found)
    called = _called(paths)
    agents_of = await lookup.version_agents(called) if called else {}
    _overflow(paths, agents_of, found)
    return found
