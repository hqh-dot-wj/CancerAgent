"""运行时的状态与错误码（docs/design/agent-v1.md 第 5、9.2 节）。表、引擎、接口和事件共用。"""

from __future__ import annotations

from enum import StrEnum, auto

from app.core.codes import CodeEnum


class RunStatus(StrEnum):
    QUEUED = "queued"  # 只有任务型：进了队列、还没被 worker 取走
    RUNNING = "running"
    PAUSED = "paused"  # M2.3：等工具确认或人工输入
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"  # 心跳超时，被巡检标记


TERMINAL_RUN_STATUSES = frozenset(
    {RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.CANCELLED, RunStatus.INTERRUPTED}
)
# 调试运行的并发上限按这两种状态计数（第 8 节）
ACTIVE_RUN_STATUSES = frozenset({RunStatus.QUEUED, RunStatus.RUNNING})


class StepStatus(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"
    PAUSED = "paused"
    CANCELLED = "cancelled"


class DebugMode(StrEnum):
    FULL = "full"
    SINGLE_NODE = "single_node"  # M2.2
    FROM_NODE = "from_node"  # M2.2


class PendingKind(StrEnum):
    """待处理项的种类（第 5.3 节，M2.3）。"""

    TOOL_CONFIRMATION = "tool_confirmation"
    HUMAN_INPUT = "human_input"


class RunErrorCode(CodeEnum):
    """写在 run.error_code、run_step.error_code 和 run.error 事件里。"""

    NODE_TIMEOUT = auto()
    RUN_TIMEOUT = auto()
    NODE_LIMIT_EXCEEDED = auto()
    TOKEN_LIMIT_EXCEEDED = auto()
    STEP_LIMIT_EXCEEDED = auto()
    MODEL_UNAVAILABLE = auto()
    MODEL_ERROR = auto()
    OUTPUT_INVALID = auto()
    CLASSIFIER_NO_MATCH = auto()
    RETRIEVAL_FAILED = auto()
    TOOL_FAILED = auto()
    TOOL_TIMEOUT = auto()
    TOOL_REJECTED = auto()
    HTTP_FAILED = auto()
    HTTP_TARGET_NOT_ALLOWED = auto()
    REPUBLISH_REQUIRED = auto()
    TOOL_UNAVAILABLE = auto()
    TOOL_ARGUMENTS_INVALID = auto()
    SUBFLOW_FAILED = auto()
    ITERATION_TOO_MANY_ITEMS = auto()
    # 代码节点和沙箱（executor-v1.md 8.4）
    CODE_FAILED = auto()
    CODE_TIMEOUT = auto()
    CODE_RESOURCE_LIMIT = auto()
    CODE_OUTPUT_INVALID = auto()
    SANDBOX_UNAVAILABLE = auto()
    # 容器里的节点、子运行要暂停（第 28.3 节）
    PAUSE_UNSUPPORTED = auto()
    END_NOT_REACHED = auto()
    INTERRUPTED = auto()
    INTERNAL_ERROR = auto()


# 节点错误策略里的 retry 只对这些生效（第 9.2 节「可重试」一列）
RETRYABLE_NODE_ERRORS = frozenset(
    {
        RunErrorCode.NODE_TIMEOUT,
        RunErrorCode.MODEL_UNAVAILABLE,
        RunErrorCode.OUTPUT_INVALID,
        RunErrorCode.CLASSIFIER_NO_MATCH,
        RunErrorCode.RETRIEVAL_FAILED,
        RunErrorCode.TOOL_FAILED,
        RunErrorCode.TOOL_TIMEOUT,
        RunErrorCode.HTTP_FAILED,
        RunErrorCode.SANDBOX_UNAVAILABLE,
    }
)
# run.error 事件的 retryable：用户重新发起是否可能成功
RETRYABLE_RUN_ERRORS = frozenset(
    {RunErrorCode.MODEL_UNAVAILABLE, RunErrorCode.RUN_TIMEOUT, RunErrorCode.INTERRUPTED}
)
