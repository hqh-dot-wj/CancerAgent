"""一次执行里暂停与恢复的账（docs/design/agent-v1.md 第 14.7 节），RunExecution 用。

- 节点返回 paused：要有待处理项，resume_data 要能存成 JSON，
  否则按内部错误让节点失败（accept_pause）。
  步骤改为 paused、不写结束时间，发 node.end(status=paused)；调度不再启动新节点（scheduler.py）。
- 跟着来源 S 流式转发的回复节点：S 停下时分接口以失败关上，回复节点随 S 一起停下，
  记下它已经交出的文本；恢复后跟着 S 新的增量接着转发，S 之前的一段和 S 停下前的文本不再推一遍，
  步骤里的全文是两段拼起来。
- 这一段以别的原因结束（失败、取消、超时）时，停下的步骤改为 cancelled（release）。
- 恢复：步骤沿用原来的 id、开始时间和第几次尝试，重发 node.start；执行器的 resume 拿到暂停时的
  resume_data 和处理结果。步骤的用量：执行器给了 usage 就用它（这个步骤到此为止的合计，整个覆盖），
  没给就是暂停前的加上这一段计的。整次运行的 token、执行次数、活动时间接着上一段算。
- resume_data 里可能有系统提示词、检索到的资料：只存进 run.state.paused，不进日志、不经接口返回。
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from app.runtime.engine.context import (
    NodeOutcome,
    PlannedNode,
    ResumeInput,
    StepUsage,
    failed,
)
from app.runtime.engine.events import NodeEndData, PendingItem
from app.runtime.engine.node_context import MissedQuery, RunBudget, add_usage
from app.runtime.engine.pause_state import (
    AnswerTexts,
    Carried,
    HeldNode,
    MissedItem,
    PauseOutcome,
    PauseState,
    StoredUsage,
)
from app.runtime.engine.pool import encode_json
from app.runtime.engine.scheduler import INTERNAL_MESSAGE
from app.runtime.engine.steps import StepRecord, StepSink
from app.runtime.engine.streaming import AnswerSequencer
from app.runtime.enums import RunErrorCode, StepStatus

__all__ = ["ANSWER_TEXT_KEY", "PauseBook", "accept_pause"]

logger = logging.getLogger("app.runtime.engine")

# 回复节点步骤详情里的全文（nodes/answer.py）
ANSWER_TEXT_KEY = "text"
MS_PER_SECOND = 1000


def accept_pause(planned: PlannedNode, outcome: NodeOutcome) -> NodeOutcome:
    """执行器要暂停：要有待处理项，resume_data 要能存进 run.state；不符按内部错误让节点失败。"""
    if not outcome.pending:
        logger.error("节点要求暂停，但没有待处理项：node=%s", planned.id)
        return failed(RunErrorCode.INTERNAL_ERROR, INTERNAL_MESSAGE, usage=outcome.usage)
    try:
        encode_json(dict(outcome.resume_data or {}))
    except (TypeError, ValueError):
        logger.error("节点暂停时给的 resume_data 不能存成 JSON：node=%s", planned.id)
        return failed(RunErrorCode.INTERNAL_ERROR, INTERNAL_MESSAGE, usage=outcome.usage)
    return outcome


@dataclass(slots=True)
class _Held:
    """这一段停下的一个节点：存进 run.state 的，和它的步骤、待处理项。"""

    node: HeldNode
    step: StepRecord
    pending: tuple[PendingItem, ...]


class PauseBook:
    """carried 是恢复时从上一段接过来的现场，从开始节点跑起时为 None。"""

    def __init__(
        self,
        run_id: uuid.UUID,
        carried: Carried | None,
        steps: StepSink,
        now: Callable[[], datetime],
    ) -> None:
        self._run_id = run_id
        self._carried = carried
        self._steps = steps
        self._now = now
        nodes = carried.pause.nodes if carried is not None else ()
        self._before: dict[str, HeldNode] = {node.node_id: node for node in nodes}
        self._held: dict[str, _Held] = {}

    # ---------------------------------------------------------------- 接过来的

    @property
    def executions(self) -> int:
        return 0 if self._carried is None else self._carried.node_executions

    @property
    def active_ms(self) -> int:
        """上一段为止的活动时间，不含暂停。"""
        return 0 if self._carried is None else self._carried.active_ms

    @property
    def resumed_ids(self) -> tuple[str, ...]:
        return tuple(self._before)

    def time_left(self, timeout_seconds: float) -> float:
        """这一段还能跑多久：恢复时是暂停那一刻剩下的，暂停等待的时间不算。"""
        if self._carried is None:
            return timeout_seconds
        return self._carried.pause.remaining_ms / MS_PER_SECOND

    def restore(self, budget: RunBudget, sequencer: AnswerSequencer) -> None:
        """把上一段的 token、没检索到的查询、回复节点的文本放回去。"""
        if self._carried is None:
            return
        pause = self._carried.pause
        budget.used = self._carried.used
        budget.missed.extend((item.kb_ids, item.query) for item in pause.missed)
        sequencer.restore(pause.answers.sent, pause.answers.buffered)

    def resumed(self, node_id: str) -> HeldNode:
        return self._before[node_id]

    def resume_input(self, held: HeldNode) -> ResumeInput:
        if self._carried is None:
            raise RuntimeError("从开始节点跑起的运行没有可恢复的节点")
        return self._carried.resume_input(held)

    def relayed(self, node_id: str) -> str | None:
        """恢复的回复节点在暂停前已经交出的文本；不是随来源停下的回复节点时为 None。"""
        held = self._before.get(node_id)
        return None if held is None else held.relayed

    def reopen(
        self, planned: PlannedNode, held: HeldNode, step_input: Mapping[str, Any] | None
    ) -> StepRecord:
        """沿用暂停时的步骤：同一个 id、开始时间，状态回到 running。详情等节点结束时整个覆盖。"""
        usage = held.usage.to_usage()
        step = StepRecord(
            id=uuid.UUID(held.step_id),
            run_id=self._run_id,
            node_id=planned.id,
            node_type=planned.type.value,
            status=StepStatus.RUNNING,
            started_at=held.started_at,
            attempt=held.attempt,
            input=step_input,
            usage=None if usage == StepUsage() else usage,
        )
        self._steps.put(step)
        return step

    def step_usage(self, node_id: str, reported: StepUsage | None, charged: StepUsage) -> StepUsage:
        """执行器给的是这个步骤到此为止的合计；没给时是暂停前的加上这一段计的。"""
        if reported is not None:
            return reported
        held = self._before.get(node_id)
        return charged if held is None else add_usage(held.usage.to_usage(), charged)

    def with_relayed(self, node_id: str, outcome: NodeOutcome) -> NodeOutcome:
        """恢复的回复节点只转发了后一段：步骤里的全文补上暂停前交出的那段。"""
        relayed = self.relayed(node_id)
        if not relayed or outcome.status != "succeeded":
            return outcome
        detail = dict(outcome.detail or {})
        detail[ANSWER_TEXT_KEY] = relayed + str(detail.get(ANSWER_TEXT_KEY) or "")
        return replace(outcome, detail=detail)

    # ---------------------------------------------------------------- 这一段停下的

    def hold(
        self, planned: PlannedNode, step: StepRecord, measured: tuple[NodeOutcome, StepUsage]
    ) -> None:
        """节点停下了：步骤已经按 paused 写好，这里记下恢复要的东西。"""
        outcome, usage = measured
        data = outcome.resume_data
        node = HeldNode(
            node_id=planned.id,
            node_type=planned.type.value,
            step_id=str(step.id),
            started_at=step.started_at,
            items=tuple(item.item_id for item in outcome.pending),
            resume_data=None if data is None else dict(data),
            usage=StoredUsage.of(usage),
            attempt=step.attempt,
        )
        self._held[planned.id] = _Held(node, step, outcome.pending)

    def follows_paused(self, source_id: str) -> bool:
        return source_id in self._held

    def hold_follower(
        self, planned: PlannedNode, step: StepRecord, source_id: str, relayed: str
    ) -> NodeEndData:
        """回复节点随来源一起停下：步骤改为 paused，详情里是已经交出的文本。返回要发的 node.end。"""
        step.status = StepStatus.PAUSED
        step.detail = {ANSWER_TEXT_KEY: relayed} if relayed else None
        self._steps.put(step)
        node = HeldNode(
            node_id=planned.id,
            node_type=planned.type.value,
            step_id=str(step.id),
            started_at=step.started_at,
            stream_source=source_id,
            relayed=relayed,
        )
        self._held[planned.id] = _Held(node, step, ())
        return NodeEndData(node_id=planned.id, step_id=str(step.id), status="paused")

    def release(self) -> None:
        """这一段没有以暂停结束：停下的步骤改为 cancelled。"""
        now = self._now()
        for held in self._held.values():
            held.step.status = StepStatus.CANCELLED
            held.step.ended_at = now
            self._steps.put(held.step)
        self._held.clear()

    def outcome(
        self,
        *,
        ready: Sequence[str],
        remaining_ms: int,
        answers: tuple[Mapping[str, str], Mapping[str, str]],
        missed: Iterable[MissedQuery],
    ) -> PauseOutcome:
        """这一段以暂停结束：存进 run.state 的现场，待处理项按节点停下的先后。"""
        sent, buffered = answers
        state = PauseState(
            nodes=tuple(held.node for held in self._held.values()),
            ready=tuple(ready),
            remaining_ms=max(remaining_ms, 0),
            answers=AnswerTexts(sent=dict(sent), buffered=dict(buffered)),
            missed=tuple(MissedItem(kb_ids=kb_ids, query=query) for kb_ids, query in missed),
        )
        pending = tuple(item for held in self._held.values() for item in held.pending)
        return PauseOutcome(state=state, pending=pending)
