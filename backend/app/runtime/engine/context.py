"""节点执行器的接口（docs/design/agent-v1.md 第 14.4、28.5 节）。

执行器不碰数据库：读变量、渲染模板、发事件、调模型和检索都经 NodeContext；
步骤和运行状态由引擎写。NodeContext 的具体实现在 R1 的引擎里，执行器（R1、R2）只依赖这里的协议。

M2.4 多两件事，也经 NodeContext：容器的一轮（run_body，引擎的 BodyRuns 实现），
子运行（call_agent，引擎的 ChildRuns 实现）。没装配的运行用 NoBodyRuns、NoChildRuns，调到就失败。
M4.3 的产出文件也一样（store-v1.md 10.5）：save_output_files、load_input_files 由 RunFiles 实现。
"""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol

from app.agent.dsl import AnyNode, NodeType, OutputDecl, Ref, SnapshotBinding, ValueOrRef
from app.agent.enums import AgentKind
from app.iam.principal import Principal
from app.knowledge.retrieval import RetrievalRequest, RetrievalResult
from app.model_hub.domain import ChatRequest, ChatResponse, ChatStreamEvent, UsagePurpose
from app.runtime.engine.events import (
    EventModel,
    HumanInputItem,
    PendingForm,
    PendingItem,
    PendingTool,
    RunEventName,
    ToolConfirmationItem,
)
from app.runtime.enums import RunErrorCode
from app.toolhub.service import (
    SkillInputFile,
    SkillOutputFile,
    ToolCallContext,
    ToolhubService,
)

if TYPE_CHECKING:
    # 只用作注解（RunMeta.targets）：执行器只依赖这里的协议，不跟着 agent 的服务层导入
    from app.agent.service import AgentIo

NodeStatus = Literal["succeeded", "failed", "paused"]
# 变量池的键：（命名空间, 名字）
VarKey = tuple[str, str]
# 文件值 {id, name, mime_type, size}（store-v1.md 10.5）。用到的地方只认 id，再去库里查
FileValue = dict[str, Any]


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
class ResumeInput:
    """恢复时交回执行器的：暂停时它给的 resume_data，和它这几个待处理项的处理结果。

    一个节点一次可以停在几个待处理项上（模型一次返回几个工具调用），全部处理完才恢复；
    resolutions 的顺序同暂停时的 pending。
    """

    data: Mapping[str, Any]
    resolutions: tuple[Resolution, ...]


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
    # 快照里各绑定暴露的操作、函数名和确认策略（第 12.3 节，M2.3）；键是绑定 ID
    bindings: Mapping[str, SnapshotBinding] = field(default_factory=dict)
    # 快照的 subflows：调用点 → 锁定的目标版本（第 28.4 节，M2.4）
    subflows: Mapping[str, str] = field(default_factory=dict)
    # 子运行的深度：顶层为 0，子流程、智能体工具每调一层加 1（第 28.5 节）
    call_depth: int = 0
    parent_run_id: str | None = None
    # subflows 里各版本的输入输出（app.agent.service.describe_versions），键是版本 id；
    # 准备时一次取好。子运行建行、智能体工具生成函数都用它；已删除的智能体的版本不在里面
    targets: Mapping[str, AgentIo] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class BodyRound:
    """容器的一轮（第 28.5 节）。index 从 0 起；total 是迭代的总项数，循环为 None。"""

    index: int
    values: Mapping[str, Any]  # 容器变量：迭代 {item, index}，循环 {index, 各循环变量}
    collect: tuple[VarKey, ...] = ()  # 这一轮跑完时要取回的值：规格的 body_ref_sites 里的引用
    total: int | None = None


@dataclass(frozen=True, slots=True)
class BodyResult:
    """一轮的结果：collect 里各引用这一轮的值，没跑到的节点为 None。"""

    status: Literal["succeeded", "failed"]
    values: Mapping[VarKey, Any] = field(default_factory=dict)
    error: NodeError | None = None


@dataclass(frozen=True, slots=True)
class AgentCall:
    """调一个子运行（第 28.5 节）。call_site 是第 28.4 节的调用点，按它从 RunMeta.subflows 取版本。

    inputs：任务型目标的输入；对话型目标是 {"query": …}。
    """

    call_site: str
    inputs: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class AgentCallResult:
    """子运行的结果。outputs：任务型是结束节点的输出，对话型是 {"text": 回答}。"""

    run_id: str
    status: Literal["succeeded", "failed", "cancelled"]
    kind: AgentKind
    outputs: Mapping[str, Any] = field(default_factory=dict)
    usage: StepUsage = field(default_factory=StepUsage)
    error: NodeError | None = None


@dataclass(frozen=True, slots=True)
class InputFile:
    """技能节点的一个输入文件，都取自 run_file 的记录：source 交给 toolhub，类型给模型看。"""

    source: SkillInputFile
    mime_type: str


class BodyRuns(Protocol):
    """跑容器的一轮（engine/body.py）。step_id 是容器的步骤，内部节点的步骤挂在它下面。"""

    async def run(
        self, container: PlannedNode, step_id: str, iteration: BodyRound
    ) -> BodyResult: ...


class ChildRuns(Protocol):
    """新建一个子运行，在当前进程里跑完（engine/children.py）。"""

    async def call(
        self, parent: RunMeta, call: AgentCall, *, remaining_seconds: float
    ) -> AgentCallResult: ...


class RunFiles(Protocol):
    """技能产出的文件（engine/files.py）：记下来换成文件值，再按文件值取回。"""

    async def save(
        self, meta: RunMeta, step_id: str, files: Sequence[SkillOutputFile]
    ) -> tuple[FileValue, ...]: ...

    async def load(self, meta: RunMeta, values: Sequence[Any]) -> tuple[InputFile, ...]: ...


class NoBodyRuns:
    """没装配容器的运行（如单元测试里的替身）：调到就是引擎的错。"""

    async def run(self, container: PlannedNode, step_id: str, iteration: BodyRound) -> BodyResult:
        raise NodeExecutionError(RunErrorCode.INTERNAL_ERROR, "这次运行不能跑容器")


class NoChildRuns:
    """没装配子运行的运行：子流程、智能体工具按失败处理。"""

    async def call(
        self, parent: RunMeta, call: AgentCall, *, remaining_seconds: float
    ) -> AgentCallResult:
        raise NodeExecutionError(RunErrorCode.SUBFLOW_FAILED, "这次运行不能调用子流程")


class NoRunFiles:
    """没装配文件的运行：调到就是引擎的错。"""

    async def save(
        self, meta: RunMeta, step_id: str, files: Sequence[SkillOutputFile]
    ) -> tuple[FileValue, ...]:
        raise NodeExecutionError(RunErrorCode.INTERNAL_ERROR, "这次运行不能保存文件")

    async def load(self, meta: RunMeta, values: Sequence[Any]) -> tuple[InputFile, ...]:
        raise NodeExecutionError(RunErrorCode.INTERNAL_ERROR, "这次运行不能读取文件")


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

    @property
    def toolhub(self) -> ToolhubService:
        """工具和 HTTP 请求的门面（M2.3）：每次调用自己开会话，不抛业务异常。"""
        ...

    def tool_call(self, call_id: str) -> ToolCallContext:
        """这个步骤一次工具调用的上下文；工具节点和 HTTP 请求节点的 call_id 固定为 "node"。"""
        ...

    def pending_confirmation(self, tool: PendingTool) -> ToolConfirmationItem:
        """一项工具确认（第 5.3 节）：item_id、步骤、时间由引擎填，按平台设置的时长截止。"""
        ...

    def pending_input(self, form: PendingForm, timeout_minutes: int) -> HumanInputItem:
        """一项人工输入：按节点配置的时长截止，不超过平台上限。"""
        ...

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

    async def run_body(self, iteration: BodyRound) -> BodyResult:
        """跑容器的一轮，只有迭代、循环的执行器用（第 28.5 节）。"""
        ...

    async def call_agent(self, call: AgentCall) -> AgentCallResult:
        """新建一个子运行并等它跑完：子流程节点、智能体工具用（第 28.5 节）。"""
        ...

    async def save_output_files(self, files: Sequence[SkillOutputFile]) -> tuple[FileValue, ...]:
        """把技能产出的文件记进 run_file，返回文件值，顺序不变。立即写库，不等步骤攒批。"""
        ...

    async def load_input_files(self, values: Sequence[Any]) -> tuple[InputFile, ...]:
        """按文件值取文件，顺序不变，重复的只留一个。只认发起人自己发起的运行产出的；
        有一个找不到、不是他的、过期或已经清掉，就让节点失败（TOOL_FAILED），不说是哪一种。"""
        ...


class NodeExecutor(Protocol):
    async def run(self, node: PlannedNode, ctx: NodeContext) -> NodeOutcome: ...

    async def resume(
        self, node: PlannedNode, ctx: NodeContext, resumed: ResumeInput
    ) -> NodeOutcome:
        """接着暂停前往下做；可以再次返回 paused（比如模型拿到确认结果后又要调需确认的工具）。"""
        ...


class NonPausingExecutor:
    """不会暂停的节点继承它：resume 不会被调用，调到就是引擎的错。"""

    async def resume(
        self, node: PlannedNode, ctx: NodeContext, resumed: ResumeInput
    ) -> NodeOutcome:
        raise RuntimeError(f"节点 {node.id}（{node.type}）不会暂停，不能恢复")


def failed(code: RunErrorCode, message: str, **extra: Any) -> NodeOutcome:
    """失败的结果；extra 原样传给 NodeOutcome（如 usage、detail）。"""
    return NodeOutcome(status="failed", error=NodeError(code, message), **extra)


# 工具调用的幂等键：同一次运行、同一个节点路径、同一个调用 id 算出同一个，重试沿用
IDEMPOTENCY_KEY_LENGTH = 32
TOOL_NODE_CALL_ID = "node"


def tool_call_context(
    meta: RunMeta,
    *,
    step_id: str,
    node_path: str,
    call_id: str,
    deadline: float,
    attempt: int = 1,
) -> ToolCallContext:
    """组装 ToolCallContext（agent-v1.md 第 7 节）。deadline 是整次运行的截止时刻（monotonic）。

    技能会话是一个步骤的一次尝试（store-v1.md 10.1）：暂停后恢复不变，重试换一个。
    """
    seed = f"{meta.run_id}\n{node_path}\n{call_id}".encode()
    key = hashlib.sha256(seed).hexdigest()[:IDEMPOTENCY_KEY_LENGTH]
    return ToolCallContext(
        run_id=meta.run_id,
        step_id=step_id,
        node_path=node_path,
        call_id=call_id,
        idempotency_key=key,
        user_id=meta.principal.user_id,
        agent_id=meta.agent_id,
        agent_version_id=meta.agent_version_id,
        deadline=deadline,
        session_key=f"{step_id}-{attempt}",
    )
