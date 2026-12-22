"""节点执行器的接口（docs/design/agent-v1.md 第 14.4 节）。

执行器不碰数据库：读变量、渲染模板、发事件、调模型和检索都经 NodeContext；
步骤和运行状态由引擎写。NodeContext 的具体实现在 R1 的引擎里，执行器（R1、R2）只依赖这里的协议。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from app.agent.dsl import AnyNode, NodeType, OutputDecl, Ref, ValueOrRef
from app.agent.enums import AgentKind
from app.iam.principal import Principal
from app.knowledge.retrieval import RetrievalRequest, RetrievalResult
from app.model_hub.domain import ChatRequest, ChatResponse, ChatStreamEvent, UsagePurpose
from app.runtime.engine.events import EventModel, PendingItem, RunEventName
from app.runtime.enums import RunErrorCode

NodeStatus = Literal["succeeded", "failed", "paused"]


class RunCancelledError(Exception):
    """收到取消标记：执行器不要捕获，让它一路抛到引擎。"""


class NodeExecutionError(Exception):
    """执行器内部用：抛出后由执行器自己转成 failed 的 NodeOutcome，或由引擎兜底转换。"""

    def __init__(self, code: RunErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class PlannedNode:
    """执行计划里的一个节点：plan.py 由快照编译，出口和输出声明已算好。"""

    id: str
    type: NodeType
    node: AnyNode
    handles: tuple[str, ...]
    outputs: tuple[OutputDecl, ...]
    parent_id: str | None = None


@dataclass(frozen=True, slots=True)
class StepUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    cost_cny: float = 0.0
    models: tuple[str, ...] = ()  # 实际用到的模型 ID，路由降级时可能不止一个


@dataclass(frozen=True, slots=True)
class NodeError:
    code: RunErrorCode
    message: str


@dataclass(frozen=True, slots=True)
class Resolution:
    """待处理项的处理结果，恢复时交回执行器（M2.3）。"""

    item_id: str
    approved: bool | None = None  # 工具确认
    action_id: str | None = None  # 人工输入点的按钮；超时为 timeout
    values: Mapping[str, Any] = field(default_factory=dict)
    timed_out: bool = False


@dataclass(frozen=True, slots=True)
class NodeOutcome:
    status: NodeStatus
    outputs: Mapping[str, Any] = field(default_factory=dict)
    handles: tuple[str, ...] = ("out",)
    usage: StepUsage | None = None
    detail: Mapping[str, Any] | None = None
    error: NodeError | None = None
    pending: tuple[PendingItem, ...] = ()  # status 为 paused 时才有
    resume_data: Mapping[str, Any] | None = None  # 恢复时原样交回执行器


@dataclass(frozen=True, slots=True)
class HistoryTurn:
    """对话型的一轮历史：用户的 query 和最后的 answer（第 15.3 节）。"""

    query: str
    answer: str


@dataclass(frozen=True, slots=True)
class RunMeta:
    """principal 是发起人：检索按他的授权过滤（第 13.4 节），计量归属也记他。"""

    run_id: str
    agent_id: str
    agent_version_id: str | None
    kind: AgentKind
    debug: bool
    principal: Principal
    department_id: str | None  # 计量归属用的直属部门；有多个时取第一个
    conversation_id: str | None  # 对话型的会话；调试运行是调试会话 ID
    purpose: UsagePurpose  # chat、agent_task 或 agent_debug（第 15.5 节）


class RuntimeModelHub(Protocol):
    """运行时用到的模型中心门面。"""

    async def chat(self, request: ChatRequest) -> ChatResponse: ...

    def chat_stream(self, request: ChatRequest) -> AsyncIterator[ChatStreamEvent]: ...


class RuntimeRetrieval(Protocol):
    """检索门面：每次调用自己开会话，带上发起人的 Principal（在 request 里）。"""

    async def retrieve(self, request: RetrievalRequest) -> RetrievalResult: ...


class NodeContext(Protocol):
    @property
    def meta(self) -> RunMeta: ...

    @property
    def step_id(self) -> str: ...

    @property
    def attempt(self) -> int: ...

    @property
    def model_hub(self) -> RuntimeModelHub: ...

    @property
    def retrieval(self) -> RuntimeRetrieval: ...

    def resolve(self, value: Ref | ValueOrRef) -> Any:
        """取引用的值，或常量本身；被跳过的节点的输出是 None。"""
        ...

    def render(self, template: str) -> str:
        """按第 2.6 节渲染模板，超长时截断并记一条警告到步骤。"""
        ...

    def history(self, turns: int) -> tuple[HistoryTurn, ...]:
        """最近 turns 轮对话，旧的在前；任务型恒为空。"""
        ...

    def streams_text(self) -> bool:
        """有回复节点在流式转发这个节点的 text：为真时用 chat_stream，并调 stream_text。"""
        ...

    def stream_text(self, text: str) -> None:
        """把文本增量写进分接口（第 14.6 节），由回复节点转成 delta。"""
        ...

    def assign_conversation(self, name: str, value: Any) -> None:
        """写进本次运行的会话变量暂存区：下游读到新值，运行成功时才写回会话（第 16 节）。"""
        ...

    async def emit(self, event: RunEventName, data: EventModel) -> None:
        """立即发一条事件，不经过步骤缓冲。"""
        ...

    def check_cancelled(self) -> None:
        """收到取消时抛 RunCancelledError；模型流式输出时每收到一段调一次。"""
        ...

    def remaining_seconds(self) -> float:
        """这个节点还能跑多久：节点超时和整次运行剩余时间取小。"""
        ...

    def charge_tokens(self, usage: StepUsage) -> None:
        """计入整次运行的 token；超了抛 NodeExecutionError(TOKEN_LIMIT_EXCEEDED)。"""
        ...

    def report_missed_query(self, kb_ids: tuple[str, ...], query: str) -> None:
        """记下没检索到的查询，运行结束后再异步上报；调试运行忽略（第 15.1 节）。"""
        ...


class NodeExecutor(Protocol):
    async def run(self, node: PlannedNode, ctx: NodeContext) -> NodeOutcome: ...

    async def resume(
        self, node: PlannedNode, ctx: NodeContext, resolution: Resolution
    ) -> NodeOutcome: ...


class NonPausingExecutor:
    """不会暂停的节点继承它：resume 不会被调用，调到就是引擎的错。"""

    async def resume(
        self, node: PlannedNode, ctx: NodeContext, resolution: Resolution
    ) -> NodeOutcome:
        raise RuntimeError(f"节点 {node.id}（{node.type}）不会暂停，不能恢复")


def failed(code: RunErrorCode, message: str, **extra: Any) -> NodeOutcome:
    """失败的结果；extra 原样传给 NodeOutcome（如 usage、detail）。"""
    return NodeOutcome(status="failed", error=NodeError(code, message), **extra)
