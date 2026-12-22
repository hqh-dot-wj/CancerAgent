"""图上的进度（docs/design/agent-v1.md 第 14.7、17 节）：哪些节点已经有了结论，从哪里接着调度。

- 运行结束时存进 run.state.graph：{"done": {节点 id: [选中的出口, …]}, "skipped": [节点 id, …]}。
  连线的状态由它推出来：完成节点选中的出口上的线通、其余的断，跳过节点的出线全断，不另存。
- 从这里往下跑（M2.2）用基准运行的进度：沿用的节点直接记为完成或跳过，选中的节点直接就绪；
  暂停恢复（M2.3）用暂停时存下的进度：暂停中的节点接着跑（resuming），没启动的就绪节点直接就绪。
  两者都交给 GraphState.resume。
- 从这里往下跑的起点（ResumePoint）由接口层建运行时算好，存进 run.state.resume，引擎开始时读。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from types import MappingProxyType
from typing import Any, TypeIs

__all__ = [
    "GRAPH_STATE_KEY",
    "RESUME_STATE_KEY",
    "GraphProgress",
    "PoolState",
    "Resume",
    "ResumePoint",
    "is_pool_state",
]

GRAPH_STATE_KEY = "graph"
RESUME_STATE_KEY = "resume"
_DONE = "done"
_SKIPPED = "skipped"
_POOL = "pool"
_READY = "ready"
_HISTORY_BEFORE = "history_before"

PoolState = Mapping[str, Mapping[str, Any]]


def _is_names(value: Any) -> TypeIs[list[str]]:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def is_pool_state(value: Any) -> TypeIs[PoolState]:
    """{命名空间: {名字: 值}}：run.state.pool 和起点里的变量池都是这个结构。"""
    return isinstance(value, Mapping) and all(isinstance(item, Mapping) for item in value.values())


def _parse_time(raw: Any) -> datetime | None:
    if not isinstance(raw, str):
        return None
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


@dataclass(frozen=True, slots=True)
class GraphProgress:
    """done：完成的节点 → 它选中的出口；skipped：跳过的节点。"""

    done: Mapping[str, tuple[str, ...]]
    skipped: frozenset[str]

    @property
    def settled(self) -> frozenset[str]:
        """有了结论的节点。"""
        return frozenset(self.done) | self.skipped

    def only(self, node_ids: frozenset[str]) -> GraphProgress:
        """只留这些节点的结论。"""
        done = {node_id: handles for node_id, handles in self.done.items() if node_id in node_ids}
        return GraphProgress(MappingProxyType(done), self.skipped & node_ids)

    def to_state(self) -> dict[str, Any]:
        return {
            _DONE: {node_id: list(handles) for node_id, handles in self.done.items()},
            _SKIPPED: sorted(self.skipped),
        }

    @classmethod
    def from_state(cls, raw: Any) -> GraphProgress | None:
        """存下的结构不对（没存过、老版本的运行）时返回 None。"""
        if not isinstance(raw, Mapping):
            return None
        done, skipped = raw.get(_DONE), raw.get(_SKIPPED)
        if not isinstance(done, Mapping) or not _is_names(skipped):
            return None
        if not all(_is_names(handles) for handles in done.values()):
            return None
        handles = {str(node_id): tuple(chosen) for node_id, chosen in done.items()}
        return cls(MappingProxyType(handles), frozenset(skipped))


@dataclass(frozen=True, slots=True)
class Resume:
    """接着调度的起点：progress 里的节点不再执行，也不再记步骤；ready 里的节点直接就绪。

    resuming 是暂停中的节点（暂停恢复用）：直接记为运行中，按顺序交给 NodeRunner.resume_node
    接着跑，不再占执行次数。
    """

    progress: GraphProgress
    ready: tuple[str, ...]
    resuming: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ResumePoint:
    """从这里往下跑的起点（run.state.resume）。

    pool 是沿用的变量池：不含 sys（开始时重算），已经删掉要重跑的节点的输出。history_before 是
    对话历史的截止时间：重跑的是基准运行的那一轮，历史只取那一轮之前的。
    """

    pool: PoolState
    resume: Resume
    history_before: datetime | None = None

    def to_state(self) -> dict[str, Any]:
        before = self.history_before
        return {
            _POOL: {namespace: dict(values) for namespace, values in self.pool.items()},
            GRAPH_STATE_KEY: self.resume.progress.to_state(),
            _READY: list(self.resume.ready),
            _HISTORY_BEFORE: None if before is None else before.isoformat(),
        }

    @classmethod
    def from_state(cls, raw: Any) -> ResumePoint | None:
        """结构不对时返回 None。"""
        if not isinstance(raw, Mapping):
            return None
        pool, ready = raw.get(_POOL), raw.get(_READY)
        progress = GraphProgress.from_state(raw.get(GRAPH_STATE_KEY))
        if progress is None or not _is_names(ready) or not is_pool_state(pool):
            return None
        return cls(
            pool=pool,
            resume=Resume(progress, tuple(ready)),
            history_before=_parse_time(raw.get(_HISTORY_BEFORE)),
        )
