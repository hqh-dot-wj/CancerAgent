"""引擎里的 NodeContext（docs/design/agent-v1.md 第 14.4 节；协议在 engine/context.py）。

每个步骤一个实例，整次运行共用的东西放在 RunScope 里：变量池、上限计数、取消标记、事件出口、
回复节点的排序。执行器不碰数据库，步骤和状态由引擎写。

协议之外多一个 answer_stream()：提前开始的回复节点从这里拿到 S 的分接口（engine/streaming.py）。

容器的一轮（M2.4）用另一个 RunScope：pool 是这一轮的那一层（pool.py 的 RoundPool），其余照旧共用。
按错误策略重试时每次尝试一个实例，attempt 从 1 起。幂等键的节点路径（第 27.1、28.5 节）：
主图里是节点 id，容器里是「容器 id/第几轮/节点 id」；智能体、技能节点从第 2 次尝试起再加「@n」，
重试时模型重新决定调用，同一个调用 id 可能已经是另一次调用；工具、HTTP 请求节点的不变。
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from app.agent.dsl import NS_CONV, ConstValue, NodeType, Ref, ValueOrRef, VarType
from app.agent.enums import AgentKind
from app.core.utils.ids import uuid7
from app.runtime.engine.context import (
    AgentCall,
    AgentCallResult,
    BodyResult,
    BodyRound,
    BodyRuns,
    ChildRuns,
    FileValue,
    HistoryTurn,
    InputFile,
    NoBodyRuns,
    NoChildRuns,
    NodeExecutionError,
    NoRunFiles,
    PlannedNode,
    RunCancelledError,
    RunFiles,
    RunMeta,
    RuntimeModelHub,
    RuntimeRetrieval,
    StepUsage,
    tool_call_context,
)
from app.runtime.engine.events import (
    DeltaData,
    EventModel,
    HumanInputItem,
    PendingForm,
    PendingTool,
    RunEventName,
    ToolConfirmationItem,
)
from app.runtime.engine.pool import VariablePool, value_matches
from app.runtime.engine.publisher import EventPublisher
from app.runtime.engine.render import RENDER_MAX_CHARS, render_template
from app.runtime.engine.streaming import AnswerSequencer, AnswerStream, TextTap
from app.runtime.enums import RunErrorCode
from app.runtime.json_values import storable
from app.toolhub.service import SkillOutputFile, ToolCallContext, ToolhubService

__all__ = [
    "DEFAULT_PENDING_MAX_MINUTES",
    "DEFAULT_PENDING_MINUTES",
    "EngineNodeContext",
    "MissedQuery",
    "PendingPolicy",
    "RunBudget",
    "RunScope",
    "add_usage",
]

TRUNCATED_WARNING = f"模板渲染结果超过 {RENDER_MAX_CHARS} 字符，已截断"
# 由模型决定调用哪些工具的节点
_MODEL_DRIVEN = frozenset({NodeType.AGENT, NodeType.SKILL})

# 待处理项的默认时长，同设置 RUNTIME_PENDING_TIMEOUT_MINUTES、_MAX_MINUTES 的默认值
DEFAULT_PENDING_MINUTES = 30
DEFAULT_PENDING_MAX_MINUTES = 10080

# 没检索到内容的查询：(知识库 ID, 查询)，运行结束后再上报
MissedQuery = tuple[tuple[str, ...], str]


def add_usage(total: StepUsage, extra: StepUsage) -> StepUsage:
    models = tuple(dict.fromkeys((*total.models, *extra.models)))
    return StepUsage(
        input_tokens=total.input_tokens + extra.input_tokens,
        output_tokens=total.output_tokens + extra.output_tokens,
        cost_cny=total.cost_cny + extra.cost_cny,
        models=models,
    )


@dataclass
class RunBudget:
    """整次运行共用的计数和信号（第 14.10 节）：token、截止时刻、取消标记、未命中的查询。"""

    max_tokens: int
    deadline: float  # time.monotonic() 的截止时刻
    clock: Callable[[], float] = time.monotonic
    used: StepUsage = field(default_factory=StepUsage)
    cancelled: bool = False
    missed: list[MissedQuery] = field(default_factory=list)

    @property
    def total_tokens(self) -> int:
        return self.used.input_tokens + self.used.output_tokens

    def charge(self, usage: StepUsage) -> None:
        self.used = add_usage(self.used, usage)
        if self.total_tokens > self.max_tokens:
            raise NodeExecutionError(
                RunErrorCode.TOKEN_LIMIT_EXCEEDED, f"超过整次运行的 token 上限 {self.max_tokens}"
            )

    def remaining(self) -> float:
        return max(0.0, self.deadline - self.clock())


@dataclass(frozen=True, slots=True)
class PendingPolicy:
    """待处理项的时间（第 5.3 节）：现在几点、工具确认等多久、人工输入最多等多久。"""

    now: Callable[[], datetime]
    confirmation_minutes: int = DEFAULT_PENDING_MINUTES
    max_minutes: int = DEFAULT_PENDING_MAX_MINUTES

    def window(self, minutes: int) -> tuple[datetime, datetime]:
        created = self.now()
        return created, created + timedelta(minutes=min(minutes, self.max_minutes))


@dataclass(frozen=True, slots=True)
class RunScope:
    """一次运行里各个步骤共用的东西。"""

    meta: RunMeta
    pool: VariablePool
    budget: RunBudget
    history: tuple[HistoryTurn, ...]
    publisher: EventPublisher
    sequencer: AnswerSequencer
    model_hub: RuntimeModelHub
    retrieval: RuntimeRetrieval
    toolhub: ToolhubService
    pending: PendingPolicy
    conversation_types: Mapping[str, VarType]
    # 容器的一轮（engine/body.py）、子运行（engine/children.py），第 28.5 节
    bodies: BodyRuns = field(default_factory=NoBodyRuns)
    children: ChildRuns = field(default_factory=NoChildRuns)
    # 技能的产出文件（engine/files.py）
    files: RunFiles = field(default_factory=NoRunFiles)


class EngineNodeContext:
    """一个步骤一次尝试的 NodeContext。warnings、charged 由引擎在步骤结束时收进 detail 和 usage。

    node_path 是幂等键的节点路径，容器里的节点由引擎给出；不给就是节点 id。
    """

    def __init__(
        self,
        scope: RunScope,
        node: PlannedNode,
        *,
        step_id: str,
        tap: TextTap | None = None,
        stream: AnswerStream | None = None,
        attempt: int = 1,
        node_path: str | None = None,
    ) -> None:
        self._scope = scope
        self._node = node
        self._step_id = step_id
        self._tap = tap
        self._stream = stream
        self._attempt = attempt
        self._node_path = node.id if node_path is None else node_path
        self.warnings: list[str] = []
        self.charged = StepUsage()

    @property
    def meta(self) -> RunMeta:
        return self._scope.meta

    @property
    def step_id(self) -> str:
        return self._step_id

    @property
    def attempt(self) -> int:
        return self._attempt

    @property
    def node_path(self) -> str:
        """幂等键的节点路径；智能体、技能节点从第 2 次尝试起加「@n」。"""
        if self._node.type in _MODEL_DRIVEN and self._attempt > 1:
            return f"{self._node_path}@{self._attempt}"
        return self._node_path

    @property
    def model_hub(self) -> RuntimeModelHub:
        return self._scope.model_hub

    @property
    def retrieval(self) -> RuntimeRetrieval:
        return self._scope.retrieval

    @property
    def toolhub(self) -> ToolhubService:
        return self._scope.toolhub

    def pending_confirmation(self, tool: PendingTool) -> ToolConfirmationItem:
        created, deadline = self._scope.pending.window(self._scope.pending.confirmation_minutes)
        return ToolConfirmationItem(
            kind="tool_confirmation",
            item_id=str(uuid7()),
            node_id=self._node.id,
            step_id=self._step_id,
            created_at=created,
            deadline_at=deadline,
            tool=tool,
        )

    def pending_input(self, form: PendingForm, timeout_minutes: int) -> HumanInputItem:
        created, deadline = self._scope.pending.window(timeout_minutes)
        return HumanInputItem(
            kind="human_input",
            item_id=str(uuid7()),
            node_id=self._node.id,
            step_id=self._step_id,
            created_at=created,
            deadline_at=deadline,
            form=form,
        )

    def tool_call(self, call_id: str) -> ToolCallContext:
        return tool_call_context(
            self._scope.meta,
            step_id=self._step_id,
            node_path=self.node_path,
            call_id=call_id,
            deadline=self._scope.budget.deadline,
            attempt=self._attempt,
        )

    def resolve(self, value: Ref | ValueOrRef) -> Any:
        if isinstance(value, ConstValue):
            return value.value
        return self._scope.pool.get(value.namespace, value.name)

    def render(self, template: str) -> str:
        rendered = render_template(template, self._scope.pool.get)
        if rendered.truncated:
            self.warnings.append(TRUNCATED_WARNING)
        return rendered.text

    def history(self, turns: int) -> tuple[HistoryTurn, ...]:
        if turns <= 0 or self._scope.meta.kind != AgentKind.CHAT:
            return ()
        return self._scope.history[-turns:]

    def streams_text(self) -> bool:
        return self._tap is not None

    def stream_text(self, text: str) -> None:
        if self._tap is not None:
            self._tap.write(storable(text))

    def assign_conversation(self, name: str, value: Any) -> None:
        var_type = self._scope.conversation_types.get(name)
        if var_type is None:
            raise NodeExecutionError(RunErrorCode.OUTPUT_INVALID, f"会话变量 {name} 没有声明")
        if not value_matches(value, var_type):
            message = f"会话变量 {name} 的类型应为 {var_type.value}"
            raise NodeExecutionError(RunErrorCode.OUTPUT_INVALID, message)
        self._scope.pool.put(NS_CONV, name, value)

    async def emit(self, event: RunEventName, data: EventModel) -> None:
        # 回复节点的文本按回复节点的顺序推送：排在前面的没结束，后面的先缓冲
        if (
            event == RunEventName.DELTA
            and self._node.type == NodeType.ANSWER
            and isinstance(data, DeltaData)
        ):
            await self._scope.sequencer.write(self._node.id, data.text)
            return
        await self._scope.publisher.publish(event, data)

    def check_cancelled(self) -> None:
        if self._scope.budget.cancelled:
            raise RunCancelledError

    def remaining_seconds(self) -> float:
        # M2.1 的节点没有自己的超时，只受整次运行剩余时间的限制
        return self._scope.budget.remaining()

    def charge_tokens(self, usage: StepUsage) -> None:
        self.charged = add_usage(self.charged, usage)
        self._scope.budget.charge(usage)

    def report_missed_query(self, kb_ids: tuple[str, ...], query: str) -> None:
        if not self._scope.meta.debug:
            self._scope.budget.missed.append((tuple(kb_ids), query))

    def answer_stream(self) -> AnswerStream | None:
        return self._stream

    async def run_body(self, iteration: BodyRound) -> BodyResult:
        return await self._scope.bodies.run(self._node, self._step_id, iteration)

    async def call_agent(self, call: AgentCall) -> AgentCallResult:
        return await self._scope.children.call(
            self._scope.meta, call, remaining_seconds=self.remaining_seconds()
        )

    async def save_output_files(self, files: Sequence[SkillOutputFile]) -> tuple[FileValue, ...]:
        return await self._scope.files.save(self._scope.meta, self._step_id, files)

    async def load_input_files(self, values: Sequence[Any]) -> tuple[InputFile, ...]:
        return await self._scope.files.load(self._scope.meta, values)
