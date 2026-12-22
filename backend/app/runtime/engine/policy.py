"""节点的错误策略（docs/design/agent-v1.md 第 2.8、9.2、28.5 节），主图和容器的一轮共用。

执行器失败以后按顺序处理：

1. 运行级的错误不归节点处理，照旧让运行失败：RUN_TIMEOUT、NODE_LIMIT_EXCEEDED、
   TOKEN_LIMIT_EXCEEDED、INTERRUPTED。取消不是失败，不经过这里。
2. 重试（retry_delay）：错误码可重试（RETRYABLE_NODE_ERRORS）、还没超过 max_retries、
   这一步没暂停过、还没往回复节点交出过文本，四条都满足才重试，先等 interval_ms。
3. 重试也失败以后（fallback）：
   - terminate：照旧让运行失败；
   - default：输出默认值，没给的输出为 null，走 out；问题分类走默认值里 class_id 对应的出口；
   - fail_branch：输出 error_code、error_message，其余输出为 null，走 error。
   default、fail_branch 处理过的节点，步骤照样记 failed，detail.error_handling 记处理的方式；
   对调度来说算成功结束，带上所选的出口。

这里只做判断、算出要写的输出；写变量池、记步骤、发事件由 engine/step_runner.py 做。
只有支持错误策略的节点（规格的 supports_error_policy）才看 error_policy；容器节点没有错误策略，
迭代按 on_item_error。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from app.agent.dsl import (
    FAILURE_OUTPUTS,
    HANDLE_ERROR,
    HANDLE_OUT,
    NODE_SPECS,
    ErrorPolicy,
    NodeType,
    OutputDecl,
)
from app.runtime.engine.context import NodeError, PlannedNode
from app.runtime.enums import RETRYABLE_NODE_ERRORS, RunErrorCode

__all__ = [
    "ERROR_HANDLING_KEY",
    "RUN_LEVEL_ERRORS",
    "Fallback",
    "Handling",
    "fallback",
    "is_run_level",
    "retry_delay",
]

# 不归节点的错误策略处理的错误：整次运行的上限、超时和中断
RUN_LEVEL_ERRORS = frozenset(
    {
        RunErrorCode.RUN_TIMEOUT,
        RunErrorCode.NODE_LIMIT_EXCEEDED,
        RunErrorCode.TOKEN_LIMIT_EXCEEDED,
        RunErrorCode.INTERRUPTED,
    }
)
# 步骤详情里记处理方式的键：default 或 fail_branch
ERROR_HANDLING_KEY = "error_handling"
# 问题分类的默认值按它选出口
CLASS_ID_OUTPUT = "class_id"
# 走失败分支时多出来的两个输出（第 2.8 节）
ERROR_CODE_OUTPUT, ERROR_MESSAGE_OUTPUT = (decl.name for decl in FAILURE_OUTPUTS)
MS_PER_SECOND = 1000

Handling = Literal["default", "fail_branch"]


@dataclass(frozen=True, slots=True)
class Fallback:
    """重试也失败以后的兜底：要写进变量池的输出（按 decls 检查类型）和走的出口。"""

    handling: Handling
    outputs: Mapping[str, Any]
    decls: tuple[OutputDecl, ...]
    handle: str


def is_run_level(error: NodeError) -> bool:
    return error.code in RUN_LEVEL_ERRORS


def _policy(node: PlannedNode) -> ErrorPolicy | None:
    if not NODE_SPECS[node.type].supports_error_policy:
        return None
    return node.node.error_policy


def retry_delay(
    node: PlannedNode, error: NodeError, *, attempt: int, paused: bool, delivered: bool
) -> float | None:
    """要重试时返回先等几秒，不重试为 None。

    attempt 是刚失败的这次是第几次尝试（从 1 起）；paused：这一步暂停过（恢复以后失败的不重试）；
    delivered：已经往回复节点交出过文本（重试会让用户看到两遍）。
    """
    policy = _policy(node)
    retry = None if policy is None else policy.retry
    if retry is None or error.code not in RETRYABLE_NODE_ERRORS:
        return None
    if attempt > retry.max_retries or paused or delivered:
        return None
    return max(retry.interval_ms, 0) / MS_PER_SECOND


def fallback(node: PlannedNode, error: NodeError) -> Fallback | None:
    """重试也失败以后的兜底；terminate、运行级的错误、不支持错误策略的节点为 None（运行失败）。"""
    policy = _policy(node)
    if policy is None or is_run_level(error):
        return None
    if policy.on_error == "default":
        return _with_default(node, policy.default_output or {})
    if policy.on_error == "fail_branch":
        return _with_error(node, error)
    return None


def _default_handle(node: PlannedNode, given: Mapping[str, Any]) -> str | None:
    """走 out；问题分类没有 out，走默认值里 class_id 对应的出口，不是它的类别时为 None。"""
    if node.type != NodeType.QUESTION_CLASSIFIER:
        return HANDLE_OUT if HANDLE_OUT in node.handles else None
    class_id = given.get(CLASS_ID_OUTPUT)
    return class_id if isinstance(class_id, str) and class_id in node.handles else None


def _with_default(node: PlannedNode, given: Mapping[str, Any]) -> Fallback | None:
    handle = _default_handle(node, given)
    if handle is None:
        return None
    # 键由发布校验保证是这个节点的输出名；万一不是，多出来的不写，免得整个兜底写不进去
    outputs = {decl.name: given.get(decl.name) for decl in node.outputs}
    return Fallback("default", outputs, node.outputs, handle)


def _with_error(node: PlannedNode, error: NodeError) -> Fallback | None:
    if HANDLE_ERROR not in node.handles:
        return None
    outputs: dict[str, Any] = dict.fromkeys(decl.name for decl in node.outputs)
    outputs[ERROR_CODE_OUTPUT] = error.code.value
    outputs[ERROR_MESSAGE_OUTPUT] = error.message
    return Fallback("fail_branch", outputs, (*node.outputs, *FAILURE_OUTPUTS), HANDLE_ERROR)
