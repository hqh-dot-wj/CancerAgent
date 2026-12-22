"""暂停的现场（docs/design/agent-v1.md 第 5.3、14.7 节）：存进 run.state、恢复时读回来的结构。

run.state 里和暂停有关的键：

- pending：待处理项（第 5.3 节），GET /runs/{id} 原样返回；处理掉一项去掉一项，处理完是 []。
- paused：引擎暂停时存的现场，恢复认领时置为 null（engine/runs.py 的 claim_resume）：
  - nodes：暂停中的节点，按暂停的先后。step_id 是同一个步骤，恢复后接着用；items 是它的待处理项
    （顺序同 NodeOutcome.pending）；resume_data 原样交回执行器；usage 是步骤到暂停为止的用量；
    attempt 是停下时第几次尝试（错误策略的重试，第 28.5 节），恢复后不再重试。
    跟着来源 S 流式转发的回复节点随 S 一起停下：没有待处理项，stream_source 是 S，
    relayed 是它已经交出的文本；
  - ready：已经就绪、还没启动的节点；
  - remaining_ms：整次运行还剩的活动时间，恢复时从这里接着算（暂停不计入运行超时）；
  - answers：回复节点的文本，sent 是已经推送的，buffered 是排在后面、还没轮到推送的；
  - missed：没检索到的查询，运行结束时再上报。
- resolutions：{item_id: 处理结果}，接口和巡检处理一项写一项，恢复认领时置为 null。
- pool、graph：变量池和图上的进度，结构同运行结束时（engine/progress.py），
  暂停期间变量面板照常能看。

到暂停为止的用量写在 run.usage（node_executions、active_ms 也在里面），恢复后接着累加。
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from app.runtime.engine.context import Resolution, ResumeInput, StepUsage
from app.runtime.engine.events import PendingItem
from app.runtime.engine.progress import GRAPH_STATE_KEY, GraphProgress, Resume

__all__ = [
    "PAUSED_STATE_KEY",
    "PENDING_STATE_KEY",
    "RESOLUTIONS_STATE_KEY",
    "AnswerTexts",
    "Carried",
    "HeldNode",
    "MissedItem",
    "PauseOutcome",
    "PauseState",
    "PauseStateError",
    "StoredResolution",
    "StoredUsage",
    "carried_from",
    "pending_state",
    "resolutions_state",
    "stored_pending",
    "stored_resolutions",
]

logger = logging.getLogger("app.runtime.engine")

PENDING_STATE_KEY = "pending"
PAUSED_STATE_KEY = "paused"
RESOLUTIONS_STATE_KEY = "resolutions"

_PENDING = TypeAdapter(list[PendingItem])


class PauseStateError(ValueError):
    """run.state 里暂停的现场缺了或者结构不对：恢复不了，运行按内部错误失败。"""


class StoredModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")


class StoredUsage(StoredModel):
    input_tokens: int = 0
    output_tokens: int = 0
    cost_cny: float = 0.0
    models: tuple[str, ...] = ()

    @classmethod
    def of(cls, usage: StepUsage) -> StoredUsage:
        return cls(
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cost_cny=usage.cost_cny,
            models=usage.models,
        )

    def to_usage(self) -> StepUsage:
        return StepUsage(self.input_tokens, self.output_tokens, self.cost_cny, self.models)


class HeldNode(StoredModel):
    """暂停中的一个节点。"""

    node_id: str
    node_type: str
    step_id: str
    started_at: datetime
    items: tuple[str, ...] = ()
    resume_data: dict[str, Any] | None = None
    usage: StoredUsage = StoredUsage()
    stream_source: str | None = None
    relayed: str | None = None
    # 按错误策略重试到第几次时停下的（M2.4）；恢复后的 node.start 接着用
    attempt: int = 1


class AnswerTexts(StoredModel):
    sent: dict[str, str] = Field(default_factory=dict)
    buffered: dict[str, str] = Field(default_factory=dict)


class MissedItem(StoredModel):
    kb_ids: tuple[str, ...]
    query: str


class PauseState(StoredModel):
    """run.state.paused。"""

    nodes: tuple[HeldNode, ...]
    ready: tuple[str, ...] = ()
    remaining_ms: int = Field(ge=0)
    answers: AnswerTexts = AnswerTexts()
    missed: tuple[MissedItem, ...] = ()


class StoredResolution(StoredModel):
    """run.state.resolutions 的一项。"""

    approved: bool | None = None
    action_id: str | None = None
    values: dict[str, Any] = Field(default_factory=dict)
    timed_out: bool = False

    @classmethod
    def of(cls, resolution: Resolution) -> StoredResolution:
        return cls(
            approved=resolution.approved,
            action_id=resolution.action_id,
            values=dict(resolution.values),
            timed_out=resolution.timed_out,
        )

    def to_resolution(self, item_id: str) -> Resolution:
        return Resolution(
            item_id=item_id,
            approved=self.approved,
            action_id=self.action_id,
            values=dict(self.values),
            timed_out=self.timed_out,
        )


_RESOLUTIONS = TypeAdapter(dict[str, StoredResolution])


def pending_state(items: Iterable[PendingItem]) -> list[dict[str, Any]]:
    return [item.model_dump(mode="json") for item in items]


def stored_pending(state: Mapping[str, Any] | None) -> list[PendingItem]:
    """run.state.pending；没有时为空。结构不对抛 PauseStateError。"""
    try:
        return _PENDING.validate_python((state or {}).get(PENDING_STATE_KEY) or [])
    except ValidationError as exc:
        raise PauseStateError("待处理项不能解析") from exc


def resolutions_state(resolutions: Mapping[str, StoredResolution]) -> dict[str, Any]:
    return {item_id: stored.model_dump(mode="json") for item_id, stored in resolutions.items()}


def stored_resolutions(state: Mapping[str, Any] | None) -> dict[str, StoredResolution]:
    """run.state.resolutions；没有（null）时为空。结构不对抛 PauseStateError。"""
    try:
        return _RESOLUTIONS.validate_python((state or {}).get(RESOLUTIONS_STATE_KEY) or {})
    except ValidationError as exc:
        raise PauseStateError("待处理项的处理结果不能解析") from exc


@dataclass(frozen=True, slots=True)
class PauseOutcome:
    """这一段以暂停结束：存进 run.state 的现场，和存好以后要按顺序发的待处理项。"""

    state: PauseState
    pending: tuple[PendingItem, ...]

    @property
    def deadline(self) -> datetime | None:
        """最早的截止时间，写进 run.pending_deadline_at，巡检按它找到期的运行。"""
        return min((item.deadline_at for item in self.pending), default=None)

    def state_patch(self) -> dict[str, Any]:
        """合并进 run.state 的键；上一轮的处理结果清空。"""
        return {
            PENDING_STATE_KEY: pending_state(self.pending),
            PAUSED_STATE_KEY: self.state.model_dump(mode="json"),
            RESOLUTIONS_STATE_KEY: {},
        }


@dataclass(frozen=True, slots=True)
class Carried:
    """恢复时从上一段接过来的：暂停的现场、处理结果、图上的进度和到暂停为止的用量。"""

    pause: PauseState
    resolutions: Mapping[str, StoredResolution]
    progress: GraphProgress
    used: StepUsage = StepUsage()
    node_executions: int = 0
    active_ms: int = 0

    @property
    def resume(self) -> Resume:
        """调度的起点：暂停中的节点接着跑，转发别人的回复节点排在最后，它要等来源先开始。"""
        nodes = sorted(self.pause.nodes, key=lambda node: node.stream_source is not None)
        resuming = tuple(node.node_id for node in nodes)
        return Resume(self.progress, self.pause.ready, resuming)

    def resume_input(self, held: HeldNode) -> ResumeInput:
        """交回执行器的：它暂停时给的 resume_data，和它那几项的处理结果（顺序同暂停时）。"""
        resolutions = tuple(self._resolution(item_id) for item_id in held.items)
        return ResumeInput(data=dict(held.resume_data or {}), resolutions=resolutions)

    def _resolution(self, item_id: str) -> Resolution:
        stored = self.resolutions.get(item_id)
        if stored is None:
            # 全部处理完才会恢复；真缺了按超时交回，执行器走超时的路
            logger.warning("恢复时缺少待处理项的处理结果，按超时处理：%s", item_id)
            return Resolution(item_id=item_id, timed_out=True)
        return stored.to_resolution(item_id)


def _count(usage: Mapping[str, Any], key: str) -> int:
    value = usage.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _used(usage: Mapping[str, Any]) -> StepUsage:
    try:
        cost = float(usage.get("cost_cny") or 0.0)
    except (TypeError, ValueError):
        cost = 0.0
    return StepUsage(_count(usage, "input_tokens"), _count(usage, "output_tokens"), cost)


def carried_from(state: Mapping[str, Any], usage: Mapping[str, Any]) -> Carried:
    """恢复认领时读回来的现场（state 是认领前的整份）；结构不对抛 PauseStateError。"""
    try:
        pause = PauseState.model_validate(state.get(PAUSED_STATE_KEY))
    except ValidationError as exc:
        raise PauseStateError("暂停的现场不能解析") from exc
    progress = GraphProgress.from_state(state.get(GRAPH_STATE_KEY))
    if progress is None:
        raise PauseStateError("暂停时图上的进度不能解析")
    return Carried(
        pause=pause,
        resolutions=stored_resolutions(state),
        progress=progress,
        used=_used(usage),
        node_executions=_count(usage, "node_executions"),
        active_ms=_count(usage, "active_ms"),
    )
