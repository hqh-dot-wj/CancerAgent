"""运行事件（docs/design/agent-v1.md 第 5.3、6.1 节）。

事件由引擎经 RunEventStream 写进 Redis Stream，SSE 端点原样转发。各事件 data 的字段就是这里的模型；
RunEvent 是全部事件的联合，导出进 OpenAPI，前端的事件类型由它生成。
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, RootModel

from app.agent.dsl import FieldDecl, NodeType
from app.agent.enums import AgentKind
from app.runtime.enums import RunErrorCode

# *_preview：字符串截到 2000 字符，对象序列化后截到 4 KiB；完整值从步骤接口取
PREVIEW_MAX_CHARS = 2000
PREVIEW_MAX_BYTES = 4096


class RunEventName(StrEnum):
    RUN_START = "run.start"
    NODE_START = "node.start"
    NODE_END = "node.end"
    RETRIEVAL_DONE = "retrieval.done"
    DELTA = "delta"
    TOOL_CALL = "tool.call"
    TOOL_CONFIRM_REQUIRED = "tool.confirm_required"
    HUMAN_INPUT_REQUIRED = "human_input.required"
    TOOL_RESULT = "tool.result"
    RUN_END = "run.end"
    RUN_ERROR = "run.error"


# 只给后台（调试面板、运行详情）的事件；前台在 M5 按 portal-v1.md 取舍
ADMIN_ONLY_EVENTS = frozenset(
    {
        RunEventName.NODE_START,
        RunEventName.NODE_END,
        RunEventName.TOOL_CALL,
        RunEventName.TOOL_RESULT,
    }
)
# 收到这两种以后 SSE 关闭连接
TERMINAL_EVENTS = frozenset({RunEventName.RUN_END, RunEventName.RUN_ERROR})


class EventModel(BaseModel):
    model_config = ConfigDict(frozen=True)


class TokenCount(EventModel):
    input: int = 0
    output: int = 0


class EventError(EventModel):
    code: str
    message: str


class Citation(EventModel):
    """引用的一段资料：智能体节点的 citations、retrieval.done 都是它。"""

    paragraph_id: str
    kb_id: str
    document_id: str
    document_name: str
    title_path: list[str] = Field(default_factory=list)
    page_start: int | None = None
    page_end: int | None = None
    score: float | None = None


class RetrievedItem(Citation):
    """知识检索节点 result 的一项：比引用多正文。"""

    content: str


class RunStartData(EventModel):
    run_id: str
    agent_id: str
    agent_version_id: str | None = Field(description="调试运行为 null")
    kind: AgentKind
    debug: bool


class NodeStartData(EventModel):
    """容器内的节点带 parent_step_id（容器的步骤）、iteration_index（从 0 起），
    迭代里的另带 iteration_total（总项数，循环为 null），第 28.5 节。"""

    node_id: str
    node_type: NodeType
    step_id: str
    attempt: int
    parent_step_id: str | None = None
    iteration_index: int | None = None
    iteration_total: int | None = None


class NodeEndData(EventModel):
    """跳过的节点只发 node.end，不发 node.start。"""

    node_id: str
    step_id: str
    parent_step_id: str | None = None
    iteration_index: int | None = None
    iteration_total: int | None = None
    status: Literal["succeeded", "failed", "skipped", "paused"]
    elapsed_ms: int = 0
    tokens: TokenCount = Field(default_factory=TokenCount)
    output_preview: Any = None
    error: EventError | None = None


class RetrievalDoneData(EventModel):
    node_id: str
    citations: list[Citation]


class DeltaData(EventModel):
    node_id: str = Field(description="回复节点的 id")
    text: str


class SkillCallData(EventModel):
    """技能的三个函数（store-v1.md 10.2）：激活说明、读文件、跑脚本。"""

    action: Literal["activate", "read", "run"]
    name: str = Field(description="技能名")
    path: str | None = Field(default=None, description="读文件时的路径")
    script: str | None = Field(default=None, description="跑脚本时的脚本名")


class ToolCallData(EventModel):
    """智能体工具（第 28.5 节）的调用没有 binding_id、operation，带 agent_id。

    技能的调用带 skill，binding_id 是技能的绑定；跑脚本时 operation 是脚本名，另两种没有。
    """

    node_id: str
    call_id: str
    binding_id: str | None = None
    operation: str | None = None
    agent_id: str | None = None
    skill: SkillCallData | None = None
    arguments_preview: Any = None


class ToolResultData(EventModel):
    """智能体工具的结果带 child_run_id：子运行的 ID，步骤在子运行里看。"""

    node_id: str
    call_id: str
    status: Literal["succeeded", "failed", "rejected", "timeout"]
    elapsed_ms: int = 0
    result_preview: Any = None
    child_run_id: str | None = None


class RunUsage(EventModel):
    input_tokens: int = 0
    output_tokens: int = 0
    cost_cny: float = 0.0


class RunEndData(EventModel):
    status: Literal["succeeded", "cancelled"]
    answer: str | None = Field(default=None, description="对话型：各回复节点的全文按顺序拼接")
    outputs: dict[str, Any] | None = Field(default=None, description="任务型：结束节点的输出")
    usage: RunUsage = Field(default_factory=RunUsage)
    elapsed_ms: int = 0


class RunErrorData(EventModel):
    status: Literal["failed", "interrupted"]
    code: RunErrorCode
    message: str
    retryable: bool
    node_id: str | None = None


# ---------------------------------------------------------------- 待处理项（第 5.3 节，M2.3）


class PendingTool(EventModel):
    binding_id: str
    operation: str
    title: str
    tool_name: str = Field(default="", description="工具的显示名，卡片上显示「工具名 / 操作名」")
    skill: str | None = Field(default=None, description="技能名，只有技能的脚本有")
    description: str = Field(default="", description="脚本的说明，只有技能的脚本有")
    arguments: dict[str, Any] = Field(description="原样显示，不截断")
    side_effect: bool


class PendingFormAction(EventModel):
    id: str
    label: str
    style: Literal["primary", "default", "danger"] = "default"


class PendingForm(EventModel):
    title: str
    content: str = Field(description="渲染后的 content")
    fields: list[FieldDecl] = Field(default_factory=list)
    actions: list[PendingFormAction]


class PendingItemBase(EventModel):
    item_id: str
    node_id: str
    step_id: str
    created_at: datetime
    deadline_at: datetime


class ToolConfirmationItem(PendingItemBase):
    kind: Literal["tool_confirmation"]
    tool: PendingTool


class HumanInputItem(PendingItemBase):
    kind: Literal["human_input"]
    form: PendingForm


PendingItem = Annotated[ToolConfirmationItem | HumanInputItem, Field(discriminator="kind")]


# ---------------------------------------------------------------- SSE 事件（按 event 区分）


class _Envelope(EventModel):
    id: str = Field(description="Redis Stream 条目 ID，也是 SSE 的 id，用于断点续传")


class RunStartEvent(_Envelope):
    event: Literal["run.start"]
    data: RunStartData


class NodeStartEvent(_Envelope):
    event: Literal["node.start"]
    data: NodeStartData


class NodeEndEvent(_Envelope):
    event: Literal["node.end"]
    data: NodeEndData


class RetrievalDoneEvent(_Envelope):
    event: Literal["retrieval.done"]
    data: RetrievalDoneData


class DeltaEvent(_Envelope):
    event: Literal["delta"]
    data: DeltaData


class ToolCallEvent(_Envelope):
    event: Literal["tool.call"]
    data: ToolCallData


class ToolConfirmRequiredEvent(_Envelope):
    event: Literal["tool.confirm_required"]
    data: ToolConfirmationItem


class HumanInputRequiredEvent(_Envelope):
    event: Literal["human_input.required"]
    data: HumanInputItem


class ToolResultEvent(_Envelope):
    event: Literal["tool.result"]
    data: ToolResultData


class RunEndEvent(_Envelope):
    event: Literal["run.end"]
    data: RunEndData


class RunErrorEvent(_Envelope):
    event: Literal["run.error"]
    data: RunErrorData


class RunEvent(
    RootModel[
        Annotated[
            RunStartEvent
            | NodeStartEvent
            | NodeEndEvent
            | RetrievalDoneEvent
            | DeltaEvent
            | ToolCallEvent
            | ToolConfirmRequiredEvent
            | HumanInputRequiredEvent
            | ToolResultEvent
            | RunEndEvent
            | RunErrorEvent,
            Field(discriminator="event"),
        ]
    ]
):
    """SSE 的一条事件：id、event、data 三行。只用于在 OpenAPI 里声明事件流的结构。"""


# 事件名 → data 的模型：发布前按它校验，测试也用它对照第 6.1 节
EVENT_DATA_MODELS: dict[RunEventName, type[EventModel]] = {
    RunEventName.RUN_START: RunStartData,
    RunEventName.NODE_START: NodeStartData,
    RunEventName.NODE_END: NodeEndData,
    RunEventName.RETRIEVAL_DONE: RetrievalDoneData,
    RunEventName.DELTA: DeltaData,
    RunEventName.TOOL_CALL: ToolCallData,
    RunEventName.TOOL_CONFIRM_REQUIRED: ToolConfirmationItem,
    RunEventName.HUMAN_INPUT_REQUIRED: HumanInputItem,
    RunEventName.TOOL_RESULT: ToolResultData,
    RunEventName.RUN_END: RunEndData,
    RunEventName.RUN_ERROR: RunErrorData,
}
