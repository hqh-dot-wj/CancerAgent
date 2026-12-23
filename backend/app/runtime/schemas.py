"""运行接口的请求与响应模型（docs/design/agent-v1.md 第 8 节运行一组）。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import Field

from app.agent.dsl import NodeType, VarType
from app.agent.enums import AgentKind
from app.agent.schemas import GraphInvalidProblem
from app.core.errors import ProblemDetail
from app.core.schemas import BaseSchema
from app.runtime.engine.events import PendingItem
from app.runtime.enums import DebugMode, RunErrorCode, RunStatus, StepStatus


class DebugRunCreateIn(BaseSchema):
    """inputs 只在 mode = full 时必填，按开始节点的声明校验；single_node、from_node 在 M2.2。"""

    draft_revision: int = Field(ge=1, description="必须等于当前草稿的 revision，不等返回 412")
    debug_session_id: str | None = Field(default=None, description="第一轮不填，由服务端生成")
    inputs: dict[str, Any] | None = None
    mode: DebugMode = DebugMode.FULL
    node_id: str | None = None
    base_run_id: str | None = None
    node_inputs: dict[str, Any] | None = Field(
        default=None,
        description="single_node 时手填的变量：{「命名空间.名字」: 值}，如 start.query",
    )


class DebugRunProblem(GraphInvalidProblem):
    """调试运行的 400。GRAPH_INVALID 带 issues，RUN_INPUT_INVALID 带 field，其余只有标准成员。"""

    field: str | None = Field(
        default=None,
        description="出错的输入：开始节点的字段名；单节点试跑时是 node_inputs 的键",
    )


class DebugRunCreatedOut(BaseSchema):
    run_id: str
    debug_session_id: str


class RunUsageOut(BaseSchema):
    input_tokens: int = 0
    output_tokens: int = 0
    cost_cny: float = 0.0
    node_executions: int = 0
    active_ms: int = 0


class RunErrorOut(BaseSchema):
    code: RunErrorCode
    message: str
    node_id: str | None = None


class DebugRunListItem(BaseSchema):
    id: str
    debug_session_id: str
    mode: DebugMode
    node_id: str | None
    base_run_id: str | None
    status: RunStatus
    created_at: datetime
    elapsed_ms: int | None = Field(description="还没结束时为 null")
    usage: RunUsageOut


class RunOut(BaseSchema):
    """pending 原样来自 run.state：页面刷新后不用重放事件就能把待处理卡片画回来（M2.3）。"""

    id: str
    agent_id: str
    agent_version_id: str | None = Field(description="调试运行为 null")
    kind: AgentKind
    debug: bool
    debug_session_id: str | None
    mode: DebugMode | None = Field(description="只有调试运行有")
    node_id: str | None
    base_run_id: str | None
    status: RunStatus
    created_by: str
    inputs: dict[str, Any]
    answer: str | None
    outputs: dict[str, Any] | None
    usage: RunUsageOut
    error: RunErrorOut | None
    pending: list[PendingItem]
    created_at: datetime
    started_at: datetime | None
    ended_at: datetime | None
    elapsed_ms: int | None


class StepTokensOut(BaseSchema):
    input: int = 0
    output: int = 0


class StepErrorOut(BaseSchema):
    code: str
    message: str


class RunStepOut(BaseSchema):
    """*_preview 是截断后的值；完整的 input、output 从步骤详情取。"""

    id: str
    node_id: str
    node_type: NodeType
    status: StepStatus
    attempt: int
    parent_step_id: str | None
    iteration_index: int | None
    started_at: datetime
    ended_at: datetime | None
    elapsed_ms: int | None
    tokens: StepTokensOut
    input_preview: Any = None
    output_preview: Any = None
    error: StepErrorOut | None = None


class RunStepDetailOut(RunStepOut):
    """input、output 各不超过 64 KiB，超出截断并标 truncated。"""

    input: Any = None
    output: Any = None
    input_truncated: bool = False
    output_truncated: bool = False
    detail: dict[str, Any] | None = None


class RunFileLinkOut(BaseSchema):
    """产出文件的下载地址（store-v1.md 10.5）：预签名，一律按附件下载。"""

    url: str
    expires_at: datetime
    filename: str


class RunVariableOut(BaseSchema):
    name: str
    type: VarType | None = Field(description="按这次运行的快照推导；推不出时为 null")
    value: Any = Field(default=None, description="预览，超长时截断")
    truncated: bool = False


class RunVariablesOut(BaseSchema):
    """变量池（M2.2）。运行结束（含失败、停止）或暂停时存下；还没存下时各组为空。"""

    sys: list[RunVariableOut]
    conv: list[RunVariableOut]
    nodes: dict[str, list[RunVariableOut]] = Field(description="键是节点 id，开始节点是 start")


# 一次暂停最多几个待处理项：模型一次返回几个工具调用，或几条并行分支同时停下
PENDING_DECISIONS_MAX = 20
PENDING_ITEM_ID_MAX_LENGTH = 64


class ConfirmationDecisionIn(BaseSchema):
    item_id: str = Field(max_length=PENDING_ITEM_ID_MAX_LENGTH)
    approved: bool


class ConfirmationsIn(BaseSchema):
    """处理工具确认（M2.3）：可以一次处理几项，也可以逐项处理。"""

    decisions: list[ConfirmationDecisionIn] = Field(min_length=1, max_length=PENDING_DECISIONS_MAX)


class HumanInputSubmitIn(BaseSchema):
    """提交人工输入（M2.3）：values 按表单字段校验，不合法时 400 HUMAN_INPUT_INVALID。"""

    item_id: str = Field(max_length=PENDING_ITEM_ID_MAX_LENGTH)
    action_id: str = Field(max_length=PENDING_ITEM_ID_MAX_LENGTH, description="点的按钮 id")
    values: dict[str, Any] = Field(default_factory=dict, description="{字段名: 值}")


class HumanInputProblem(ProblemDetail):
    """提交人工输入的 400 HUMAN_INPUT_INVALID。"""

    field: str | None = Field(
        default=None,
        description="出错的表单字段名；落不到字段上的（按钮不在表单上、多出来的键）不带",
    )


class PendingOut(BaseSchema):
    """处理后还剩下的待处理项；为空表示都处理完了，运行已恢复。"""

    pending: list[PendingItem]
